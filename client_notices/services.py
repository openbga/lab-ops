"""Review and issue an immutable audience, then record withdrawal or acknowledgement."""

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from itertools import islice
from uuid import UUID, uuid4

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from accounts.acting import hold_actor, share_access
from accounts.directory import human_accounts
from accounts.grant_ends import in_force
from accounts.models import User
from clients.models import Client, ClientSite, OrganizationType
from clients.services import hold_directory
from core.audit import record_event
from core.concurrency import one_reading

from . import selectors
from .models import Acknowledgement, Notice, Recipient, Withdrawal

# Posting holds one account gate per recipient until commit, as in access reviews.
# A type may match the entire directory. Stop before attempting an unbounded lock set.
MAX_RECIPIENTS = 500

STALE = "The notice or its audience changed. Review the notice again before posting."
DUPLICATE = "This review has already been posted."


@dataclass(frozen=True)
class Preview:
    notice: Notice
    recipients: list[Recipient]
    token: str

    @property
    def targets(self):
        return self.notice.target_labels


def _text(value, limit, label):
    if not isinstance(value, str) or not (value := value.strip()):
        raise ValidationError(f"Enter {label}.")
    if len(value) > limit or "\x00" in value:
        raise ValidationError(f"Use up to {limit} characters for {label}.")
    return value


def _ids(values):
    if any(type(pk) is not int or not 0 < pk < 2**63 for pk in values):
        raise ValidationError("Choose active organizations or sites.")
    return sorted(set(values))


def _audience(notice):
    """Resolve the selection to active clients, then match each current portal account once."""
    clients = Client.objects.filter(is_active=True)
    sites = defaultdict(list)
    if notice.client_ids:
        clients = clients.filter(pk__in=notice.client_ids)
    elif notice.site_ids:
        selected = (
            ClientSite.objects.filter(
                pk__in=notice.site_ids, is_active=True, client__is_active=True
            )
            .select_related("client")
            .order_by("pk")
        )
        for site in selected:
            sites[site.client_id].append(site.pk)
            notice.target_labels.append(selectors.site_target_label(site))
        if len(notice.target_labels) != len(notice.site_ids):
            raise ValidationError("Choose active sites at active organizations.")
        clients = clients.filter(pk__in=sites)
    else:
        clients = clients.filter(organization_type__in=notice.organization_types)
        notice.target_labels = [OrganizationType(code).label for code in notice.organization_types]

    if notice.client_ids:
        notice.target_labels = [
            selectors.client_target_label(client) for client in clients.order_by("pk")
        ]
        if len(notice.target_labels) != len(notice.client_ids):
            raise ValidationError("Choose active organizations.")

    users = human_accounts(
        User.objects.filter(is_active=True, client__in=clients).select_related("client")
    )
    if sites:
        users = (
            users.filter(in_force("portal_access__ends_at"))
            .select_related("portal_access")
            .prefetch_related("portal_access__sites")
        )
    for user in users.order_by("pk").iterator(chunk_size=200):
        matched = []
        if sites:
            access = getattr(user, "portal_access", None)
            if access is None or not access.applies_to(user):
                continue
            matched = sites[user.client_id]
            if not access.whole_organization:
                allowed = {site.pk for site in access.sites.all()}
                matched = [pk for pk in matched if pk in allowed]
            if not matched:
                continue
        yield Recipient(notice=notice, user=user, client=user.client, site_ids=matched)


def _token(notice, recipients):
    # The browser receives no directory data in the token. Bind names and labels too, so
    # a directory correction cannot silently change the identity shown at review.
    facts = [
        notice.preview_id,
        notice.posted_by_id,
        notice.title,
        notice.body,
        notice.starts_on,
        notice.ends_on,
        notice.requires_acknowledgement,
        notice.client_ids,
        notice.site_ids,
        notice.organization_types,
        notice.target_labels,
        [
            (
                r.user_id,
                r.user.username,
                r.user.first_name,
                r.user.last_name,
                r.user.email,
                r.client_id,
                selectors.client_target_label(r.client),
                r.site_ids,
            )
            for r in recipients
        ],
    ]
    digest = salted_hmac(
        "client_notices.publish", json.dumps(facts, cls=DjangoJSONEncoder), algorithm="sha256"
    ).hexdigest()
    return f"{notice.preview_id.hex}:{digest}"


def _review(
    actor,
    preview_id,
    *,
    title,
    body,
    starts_on,
    ends_on=None,
    requires_acknowledgement=False,
    client_ids=(),
    site_ids=(),
    organization_types=(),
    happened_at=None,
):
    posted_at = happened_at or timezone.now()
    if type(starts_on) is not date or starts_on < selectors.today(posted_at):
        raise ValidationError("Choose today or a later start date.")
    if ends_on is not None and (type(ends_on) is not date or ends_on < starts_on):
        raise ValidationError("Choose an end date on or after the start date.")
    if not isinstance(requires_acknowledgement, bool):
        raise ValidationError("Choose whether to request acknowledgement.")
    client_ids, site_ids = _ids(list(client_ids)), _ids(list(site_ids))
    organization_types = list(organization_types)
    if any(code not in OrganizationType.values for code in organization_types):
        raise ValidationError("Choose a named organization type.")
    if sum(map(bool, (client_ids, site_ids, organization_types))) != 1:
        raise ValidationError("Choose organizations, sites or organization types in one field.")
    notice = Notice(
        preview_id=preview_id,
        posted_by=actor,
        posted_at=posted_at,
        title=_text(title, 160, "a title"),
        body=_text(body, 5000, "notice text"),
        starts_on=starts_on,
        ends_on=ends_on,
        requires_acknowledgement=requires_acknowledgement,
        client_ids=client_ids,
        site_ids=site_ids,
        organization_types=sorted(set(organization_types)),
        target_labels=[],
    )
    recipients = list(islice(_audience(notice), MAX_RECIPIENTS + 1))
    if len(recipients) > MAX_RECIPIENTS:
        raise ValidationError(
            f"A notice can reach up to {MAX_RECIPIENTS} portal accounts. "
            "Choose a smaller audience and review it again."
        )
    if not recipients:
        raise ValidationError("No active portal accounts match this audience.")
    notice.recipient_count = len(recipients)
    return Preview(notice, recipients, _token(notice, recipients))


def preview(actor, **fields):
    with one_reading():
        selectors.require_manager(actor)
        return _review(actor, uuid4(), **fields)


@transaction.atomic
def publish(actor, *, token, **fields):
    """Take all access gates in key order, then re-resolve and compare the whole review."""
    selectors.require_manager(actor)
    try:
        preview_id = UUID(hex=token.split(":", 1)[0])
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValidationError(STALE) from exc
    # The lock pass and the final comparison must consume the same submitted selection.
    for key in ("client_ids", "site_ids", "organization_types"):
        if key in fields:
            fields[key] = list(fields[key])
    initial = _review(actor, preview_id, **fields)
    if not constant_time_compare(initial.token, token):
        raise ValidationError(STALE)

    user_ids = [r.user_id for r in initial.recipients]
    share_access([actor.pk, *user_ids])
    manager = hold_actor(actor)
    selectors.require_manager(manager)
    hold_directory()
    client_ids = {r.client_id for r in initial.recipients}
    client_ids.update(initial.notice.client_ids)
    if initial.notice.site_ids:
        # Also hold targeted sites' organizations with no matching account of their own.
        client_ids.update(
            ClientSite.objects.filter(pk__in=initial.notice.site_ids).values_list(
                "client_id", flat=True
            )
        )
    selectors.hold_audience(user_ids, client_ids, initial.notice.site_ids)
    reviewed = _review(manager, preview_id, **fields)
    if not constant_time_compare(reviewed.token, token):
        raise ValidationError(STALE)
    notice = reviewed.notice
    try:
        with transaction.atomic():
            notice.save(force_insert=True)
    except IntegrityError:
        if Notice.objects.filter(preview_id=preview_id).exists():
            raise ValidationError(DUPLICATE) from None
        raise
    Recipient.objects.bulk_create(reviewed.recipients)
    record_event(
        actor=manager,
        action="client_notices.posted",
        obj=notice,
        after={
            "recipient_count": notice.recipient_count,
            "requires_acknowledgement": notice.requires_acknowledgement,
            "starts_on": notice.starts_on.isoformat(),
            "ends_on": notice.ends_on.isoformat() if notice.ends_on else None,
        },
    )
    if notice.starts_on == selectors.today(notice.posted_at):
        from .delivery import schedule_for_notice

        schedule_for_notice(notice)
    return notice


@transaction.atomic
def withdraw(actor, notice, *, reason, happened_at=None):
    manager = hold_actor(actor)
    selectors.require_manager(manager)
    reason = _text(reason, 1000, "a reason for withdrawal")
    current = Notice.objects.select_for_update().get(pk=notice.pk)
    when = happened_at or timezone.now()
    if hasattr(current, "withdrawal"):
        raise ValidationError("This notice has already been withdrawn.")
    if current.ends_on and current.ends_on < selectors.today(when):
        raise ValidationError("This notice has expired.")
    withdrawal = Withdrawal.objects.create(
        notice=current, withdrawn_by=manager, withdrawn_at=when, reason=reason
    )
    record_event(
        actor=manager,
        action="client_notices.withdrawn",
        obj=current,
        after={"withdrawal_id": withdrawal.pk},
        reason=reason,
    )
    return withdrawal


@transaction.atomic
def acknowledge(actor, notice, *, happened_at=None):
    account = hold_actor(actor)
    if not account or account.client_id is None or account.client_id != actor.client_id:
        raise PermissionDenied
    recipient = Recipient.objects.filter(notice_id=notice.pk, user=account).first()
    if recipient is None:
        raise PermissionDenied
    # Withdrawal and follow-up use this same notice lock. Recheck after the last wait.
    current = Notice.objects.select_for_update().get(pk=notice.pk)
    selectors.hold_recipient(recipient)
    if not selectors.is_eligible(recipient, now=happened_at):
        raise PermissionDenied
    if not current.requires_acknowledgement:
        raise ValidationError("This notice does not ask for acknowledgement.")
    acknowledgement, created = Acknowledgement.objects.get_or_create(
        recipient=recipient, defaults={"acknowledged_at": happened_at or timezone.now()}
    )
    if created:
        record_event(
            actor=account,
            action="client_notices.acknowledged",
            obj=current,
            after={"recipient_id": recipient.pk, "acknowledgement_id": acknowledgement.pk},
        )
    return acknowledgement
