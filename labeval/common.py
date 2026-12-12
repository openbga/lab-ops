"""Shared access and transaction boundaries for Lab eVal.

Within transaction.atomic, take the acting account and module first, then the system,
then any versions or child rows. The system serializes *all* work on it. Every
write records an event on it and advances the revision checked by every form.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404
from django.utils.crypto import constant_time_compare

from accounts.acting import hold_actor
from accounts.roles import ROLES, has_role, require_staff
from core.audit import record_event
from core.modules import lock_enabled, require_enabled

from .models import RiskLevel, SoftwareSystem, SoftwareVersion

MODULE = "labeval"
STALE = (
    "This system changed after you opened the page. Review the latest record before saving again."
)
RETIRED = "This system is retired. Its records are read-only."


def may_manage(user):
    return has_role(user, "supervisor")


def may_work(user, system):
    return may_manage(user) or (user.pk == system.owner_id and has_role(user, *ROLES))


def require_worker(actor, system):
    if not may_work(actor, system):
        raise PermissionDenied("Only the system owner or a supervisor can do this.")


def require_reader(user):
    require_enabled(MODULE)
    require_staff(user)


def read_system(user, pk):
    require_reader(user)
    return get_object_or_404(
        SoftwareSystem.objects.select_related("owner", "created_by", "retired_by"), pk=pk
    )


def read_version(user, pk, version_pk):
    require_reader(user)
    return get_object_or_404(
        SoftwareVersion.objects.select_related("system__owner", "risk_level", "previous"),
        pk=version_pk,
        system_id=pk,
    )


def lock_actor(actor):
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied
    require_staff(current)
    lock_enabled(MODULE)
    return current


def lock_system(pk, revision):
    system = get_object_or_404(SoftwareSystem.objects.select_for_update(), pk=pk)
    if system.is_retired:
        raise ValidationError(RETIRED)
    if revision != system.revision:
        raise ValidationError(STALE)
    return system


def lock_version(system, version_pk):
    return get_object_or_404(system.versions.select_for_update(), pk=version_pk)


def lock_risk(risk_level):
    pk = getattr(risk_level, "pk", risk_level)
    level = RiskLevel.objects.select_for_update().filter(pk=pk, is_active=True).first()
    if not level:
        raise ValidationError({"risk_level": "Choose an active risk level."})
    return level


def text(value, field, limit=2000, *, required=True):
    value = (value or "").strip()
    if required and not value:
        raise ValidationError({field: "This field is required."})
    if len(value) > limit:
        raise ValidationError({field: f"Use at most {limit:,} characters."})
    return value


def event(actor, system, action, *, before=None, after=None, reason=""):
    system.revision += 1
    system.save(update_fields=["revision"])
    return record_event(
        actor=actor, action=action, obj=system, before=before, after=after, reason=reason
    )


def version_facts(version):
    return {
        "system_id": version.system_id,
        "name": version.system.name,
        "version_id": version.pk,
        "label": version.label,
        "supplier": version.supplier,
        "intended_use": version.intended_use,
        "configuration": version.configuration,
        "connections": version.connections,
        "risk_level": version.risk_level.name,
        "risk_reason": version.risk_reason,
        "changes": version.changes,
        "previous_id": version.previous_id,
    }


def check_internal_password(actor, password_hash):
    """Keep the stale-password check for direct fixture callers. HTTP uses signing proof."""
    if (
        not password_hash
        or not actor.has_usable_password()
        or not constant_time_compare(actor.password, password_hash)
    ):
        raise ValidationError({"confirm_password": "Your password changed. Enter it again."})


def entry_contributors(entries, followup):
    for entry in entries:
        yield entry["created_by"]
        if entry[followup]:
            yield entry[followup]["created_by"]
