"""Admin changes share one lock and revision with approvals and calls."""

from urllib.parse import urlsplit

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.utils import timezone

from accounts.acting import hold_actor
from accounts.models import User
from accounts.roles import ROLES, require_role
from core.audit import record_event

from . import base, clients
from .models import OPTIONAL_CLASSES, Client, Connection, DeskAction, Group, Policy

POLICY_ACTION = "assistants.policy_changed"
CLIENT_ACTION = "assistants.client_changed"
POLICY_FIELDS = (
    "is_enabled",
    "roles",
    "allow_portal",
    "metadata_hosts",
    "lifetime_days",
    "idle_days",
    "calls_per_minute",
    "groups",
    "classes",
    "actions",
)
CLIENT_FIELDS = ("client_id", "name", "redirect_uris", "is_active", "agreement", "allow_patient")


def values(obj, fields):
    return {key: getattr(obj, key) for key in fields}


def _begin(actor, reason):
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied
    require_role(current, "admin")
    if not (reason or "").strip():
        raise ValidationError({"reason": "Give a reason for this change."})
    return current, base.hold_policy(writing=True)


def _check_revision(revision, expected):
    if revision != expected:
        raise ValidationError(
            "These settings changed while the form was open. Your input has been kept. "
            "Reopen the form to compare the new settings before saving."
        )


def _check_flags(new, *fields):
    for field in fields:
        if not isinstance(new[field], bool):
            raise ValidationError({field: "Choose yes or no."})


def _checked(field, validate, value):
    try:
        return validate(value)
    except ValidationError as exc:
        raise ValidationError({field: exc.messages}) from exc


def _addresses(field, validate, entries):
    return list(dict.fromkeys(_checked(field, validate, entry) for entry in entries))


def _changes_for_policy(new, before):
    _check_flags(new, "is_enabled", "allow_portal")
    # Older callers editing other settings leave the action choices alone.
    new = {"actions": before["actions"], **new}
    result = {key: new[key] for key in POLICY_FIELDS}
    for key, choices in (("roles", ROLES), ("groups", Group.values), ("classes", OPTIONAL_CLASSES)):
        if set(new[key]).difference(choices):
            raise ValidationError({key: "Select only listed choices."})
        result[key] = [value for value in choices if value in new[key]]
    actions = new["actions"]
    if (
        not isinstance(actions, (list, tuple))
        or any(action not in DeskAction.values for action in actions)
        or len(actions) != len(set(actions))
    ):
        raise ValidationError({"actions": "Select each listed action at most once."})
    if Group.TICKETS not in result["groups"]:
        if set(actions).difference(before["actions"]):
            raise ValidationError({"actions": "Select Tickets under Look-up groups first."})
        # Clearing Tickets also clears its actions, even when their boxes remain checked.
        actions = []
    result["actions"] = [action for action in DeskAction.values if action in actions]
    result["metadata_hosts"] = _addresses(
        "metadata_hosts", clients.check_host, new["metadata_hosts"]
    )
    return result


def _open_connections():
    return (
        Connection.objects.select_for_update(of=("self",))
        .select_related("user")
        .filter(ended_at=None)
        .order_by("pk")
    )


def _apply_limits(actor, policy, before, reason):
    """Never revive a connection when restoring a host, account type, action or time limit."""
    open_rows = _open_connections()
    if not policy.is_enabled:
        for row in open_rows:
            base.end(row, actor=actor, reason=reason)
        return
    removed_staff = set(before["roles"]).difference(policy.roles)
    removed_portal = before["allow_portal"] and not policy.allow_portal
    removed_hosts = set(before["metadata_hosts"]).difference(policy.metadata_hosts)
    removed_actions = set(before["actions"]).difference(policy.actions)
    limits_changed = any(
        before[key] != getattr(policy, key) for key in ("idle_days", "lifetime_days")
    )
    if not (removed_staff or removed_portal or removed_hosts or removed_actions or limits_changed):
        return
    old = Policy(**before)
    if removed_staff:
        allowed_staff = User.objects.filter(client=None, groups__name__in=policy.roles)
        open_rows = open_rows.annotate(
            allowed_staff=models.Exists(allowed_staff.filter(pk=models.OuterRef("user_id")))
        )
    now = timezone.now()
    for row in open_rows:
        if (
            removed_actions.intersection(row.tools)
            or (removed_staff and not row.user.client_id and not row.allowed_staff)
            or (removed_portal and row.user.client_id)
            or (
                removed_hosts
                and row.registration_id is None
                and urlsplit(row.client_id).hostname in removed_hosts
            )
            or (
                limits_changed
                and now >= min(base.live_until(row, old), base.live_until(row, policy))
            )
        ):
            base.end(row, actor=actor, reason=reason)


@transaction.atomic
def save_policy(*, actor, expected_revision, new, reason):
    current, policy = _begin(actor, reason)
    _check_revision(policy.revision, expected_revision)
    before = values(policy, POLICY_FIELDS)
    after = _changes_for_policy(new, before)
    if before == after:
        return False
    for key, value in after.items():
        setattr(policy, key, value)
    policy.changed_by = current
    policy.revision += 1
    policy.full_clean()
    policy.save()
    _apply_limits(current, policy, before, reason.strip())
    record_event(
        actor=current,
        action=POLICY_ACTION,
        obj=policy,
        before=before,
        after=after,
        reason=reason.strip(),
    )
    return True


def _registration(client):
    return {
        **values(client, CLIENT_FIELDS),
        "agreed_by": client.agreed_by_id,
        "agreed_at": client.agreed_at.isoformat() if client.agreed_at else None,
    }


@transaction.atomic
def save_client(*, actor, pk, expected_revision, new, reason):
    current, policy = _begin(actor, reason)
    if pk is None:
        client = Client(revision=0)
        before = {}
    else:
        client = Client.objects.select_for_update().get(pk=pk)
        before = _registration(client)
    _check_revision(client.revision, expected_revision)
    _check_flags(new, "is_active", "allow_patient")
    client_id = _checked("client_id", clients.check_id, new["client_id"])
    if pk is not None and client_id != client.client_id:
        raise ValidationError("Register a new assistant to use another client ID.")
    if pk is None and Client.objects.filter(client_id=client_id).exists():
        raise ValidationError({"client_id": "An assistant already has this client ID."})
    client.client_id = client_id
    client.name = _checked("name", clients.check_name, new["name"])
    client.redirect_uris = _addresses("redirect_uris", clients.check_redirect, new["redirect_uris"])
    if not client.redirect_uris:
        raise ValidationError({"redirect_uris": "Enter at least one return address."})
    client.is_active = new["is_active"]
    client.allow_patient = new["allow_patient"]
    statement = new["agreement"].strip()
    if client.allow_patient and not client.is_active:
        raise ValidationError(
            {"allow_patient": "Only an active assistant can receive patient information."}
        )
    if client.allow_patient and not statement:
        raise ValidationError(
            {"agreement": "Record the written agreement before allowing patient information."}
        )
    if client.agreement != statement:
        client.agreement = statement
        client.agreed_by = current if statement else None
        client.agreed_at = timezone.now() if statement else None
    after = _registration(client)
    if before == after:
        return False
    client.changed_by = current
    client.revision += 1
    client.full_clean()
    client.save()
    # Even an edit to one registration invalidates an approval page drawn before it.
    policy.revision += 1
    if policy._state.adding:
        policy.changed_by = current
        policy.save()
    else:
        policy.save(update_fields=["revision"])
    for row in _open_connections().filter(client_id=client_id):
        if (
            not client.is_active
            or row.registration_id != client.pk
            or row.client_name != client.name
            or row.redirect_uri not in client.redirect_uris
            or (row.patient and (not client.allow_patient or before.get("agreement") != statement))
        ):
            base.end(row, actor=current, reason=reason.strip())
    record_event(
        actor=current,
        action=CLIENT_ACTION,
        obj=client,
        before=before,
        after=after,
        reason=reason.strip(),
    )
    return True
