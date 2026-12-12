"""Register systems and preserve an attributed record of each proposed version."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.acting import share_access
from core import history
from core.audit import record_event
from core.lookups import role_holders

from .common import (
    event,
    lock_actor,
    lock_risk,
    lock_system,
    lock_version,
    may_manage,
    require_worker,
    text,
    version_facts,
)
from .models import RiskLevel, SoftwareSystem, SoftwareVersion


def _manager(actor):
    actor = lock_actor(actor)
    if not may_manage(actor):
        raise PermissionDenied("Only supervisors manage the software register.")
    return actor


def _assignment(actor, owner):
    # Take both access gates in order before holding the acting account. A role removal or
    # deactivation of either account then waits for the transaction to finish.
    share_access([getattr(user, "pk", None) for user in (actor, owner)])
    actor = _manager(actor)
    owner = role_holders().filter(pk=getattr(owner, "pk", None)).first()
    if owner is None:
        raise ValidationError({"owner": "Choose an active member of staff with a laboratory role."})
    return actor, owner


def _name(name, limit):
    return text(" ".join((name or "").split()), "name", limit)


@transaction.atomic
@history.change
def add_risk_level(*, actor, name, rank, description=""):
    actor = _manager(actor)
    if type(rank) is not int or not 1 <= rank <= 32767:
        raise ValidationError({"rank": "Use a whole number between 1 and 32767."})
    try:
        with transaction.atomic():
            level = RiskLevel.objects.create(
                name=_name(name, 80),
                rank=rank,
                description=text(description, "description", required=False),
                created_by=actor,
            )
    except IntegrityError as exc:
        match exc.__cause__.diag.constraint_name:
            case "eval_risk_name":
                raise ValidationError({"name": "A risk level already has this name."}) from exc
            case "eval_risk_rank":
                raise ValidationError({"rank": "An active level already has this rank."}) from exc
            case _:
                raise
    history.track("eval-risk", level, created=True)
    record_event(
        actor=actor,
        action="labeval.risk_added",
        obj=level,
        after={"name": level.name, "rank": level.rank, "description": level.description},
    )
    return level


@transaction.atomic
@history.change
def retire_risk_level(*, actor, pk, reason):
    actor = _manager(actor)
    level = lock_risk(pk)
    history.track("eval-risk", level)
    level.is_active = False
    level.save(update_fields=["is_active"])
    record_event(
        actor=actor,
        action="labeval.risk_retired",
        obj=level,
        reason=text(reason, "reason"),
        before={"is_active": True},
        after={"is_active": False, "name": level.name},
    )
    return level


@transaction.atomic
@history.change
def register_system(
    *,
    actor,
    name,
    owner,
    label,
    supplier,
    intended_use,
    configuration,
    risk_level,
    risk_reason,
    connections="",
):
    actor, owner = _assignment(actor, owner)
    try:
        with transaction.atomic():
            system = SoftwareSystem.objects.create(
                name=_name(name, 200), owner=owner, created_by=actor
            )
    except IntegrityError as exc:
        if exc.__cause__.diag.constraint_name != "eval_system_name":
            raise
        raise ValidationError({"name": "A system already has this name."}) from exc
    history.track("eval", system, created=True)
    first = _insert_version(
        actor,
        system,
        label=label,
        supplier=supplier,
        intended_use=intended_use,
        configuration=configuration,
        connections=connections,
        risk_level=risk_level,
        risk_reason=risk_reason,
    )
    record_event(
        actor=actor,
        action="labeval.registered",
        obj=system,
        after={**version_facts(first), "owner_id": owner.pk, "owner": owner.get_username()},
    )
    return system


@transaction.atomic
@history.change
def change_owner(*, actor, pk, revision, owner, reason):
    actor, owner = _assignment(actor, owner)
    system = lock_system(pk, revision)
    if owner == system.owner:
        raise ValidationError({"owner": "Choose a different owner."})
    history.track("eval", system)
    before = {"owner_id": system.owner_id, "owner": system.owner.get_username()}
    system.owner = owner
    system.save(update_fields=["owner"])
    event(
        actor,
        system,
        "labeval.owner_changed",
        reason=text(reason, "reason"),
        before=before,
        after={"owner_id": owner.pk, "owner": owner.get_username()},
    )
    return system


def _insert_version(
    actor,
    system,
    *,
    label,
    supplier,
    intended_use,
    configuration,
    risk_level,
    risk_reason,
    connections="",
    previous=None,
    changes="",
):
    return SoftwareVersion.objects.create(
        system=system,
        label=text(label, "label", 100),
        supplier=text(supplier, "supplier", 200),
        intended_use=text(intended_use, "intended_use"),
        configuration=text(configuration, "configuration"),
        connections=text(connections, "connections", required=False),
        risk_level=lock_risk(risk_level),
        risk_reason=text(risk_reason, "risk_reason"),
        previous=previous,
        changes=changes,
        created_by=actor,
    )


def _create_version(actor, system, *, changes, reason, **details):
    """For a change notice, after lock_actor and lock_system in the caller's transaction."""
    require_worker(actor, system)
    if system.versions.filter(status=SoftwareVersion.Status.VALIDATING).exists():
        raise ValidationError(
            "A version is already under validation. Finish it before adding another."
        )
    history.track("eval", system)
    previous = system.versions.filter(status=SoftwareVersion.Status.APPROVED).first()
    version = _insert_version(
        actor, system, previous=previous, changes=text(changes, "changes"), **details
    )
    event(actor, system, "labeval.version_added", after=version_facts(version), reason=reason)
    return version


@transaction.atomic
@history.change(reason_field="changes")
def add_version(*, actor, pk, revision, changes, **details):
    actor = lock_actor(actor)
    system = lock_system(pk, revision)
    return _create_version(actor, system, changes=changes, reason=changes, **details)


@transaction.atomic
@history.change
def withdraw_version(*, actor, pk, revision, version_pk, reason):
    actor = lock_actor(actor)
    system = lock_system(pk, revision)
    require_worker(actor, system)
    version = lock_version(system, version_pk)
    if version.status != SoftwareVersion.Status.VALIDATING:
        raise ValidationError("Only a version under validation can be withdrawn.")
    history.track("eval", system)
    version.status = SoftwareVersion.Status.RETIRED
    version.retired_on = timezone.localdate(timezone=timezone.get_default_timezone())
    version.save(update_fields=["status", "retired_on"])
    event(
        actor,
        system,
        "labeval.version_withdrawn",
        reason=text(reason, "reason"),
        before={"version_id": version.pk, "status": SoftwareVersion.Status.VALIDATING},
        after={
            "version_id": version.pk,
            "label": version.label,
            "status": version.status,
            "retired_on": version.retired_on.isoformat(),
        },
    )
    return version
