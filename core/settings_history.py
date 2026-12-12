"""Administrator history for the signing policy and change reason catalog."""

from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.urls import reverse

from . import signing_policy
from .history import Adapter, Subject, locked
from .models import AuditEvent, ChangeReason, SigningPolicy


def _read(actor, pk, model, title):
    if not signing_policy.can_manage(actor):
        raise PermissionDenied
    try:
        item = locked(model.objects.all()).get(pk=pk)
    except model.DoesNotExist:
        raise Http404 from None
    destination = "change-reason-list" if model is ChangeReason else "security-settings"
    return Subject(item, title, reverse(destination))


def _events(item):
    return AuditEvent.objects.filter(object_type=item._meta.label_lower, object_id=str(item.pk))


def _policy_fields(values):
    if not values:
        return {}
    kinds = values.get("independent_kinds", ())
    return {
        "Require an authenticator code": values.get("require_totp"),
        "Failed attempts before a pause": values.get("failure_limit"),
        "Signing pause (minutes)": values.get("refusal_minutes"),
        "Independent signatures": ", ".join(
            signing_policy.KIND_LABELS.get(key, key) for key in kinds
        ),
    }


ADAPTERS = {
    "signing-policy": Adapter(
        "Signing policy",
        lambda actor, pk: _read(actor, pk, SigningPolicy, "Signing policy"),
        lambda row: _policy_fields(signing_policy.values(row)),
        lambda row: _events(row).filter(action=signing_policy.ACTION),
        legacy_fields=lambda actor, row, event: (
            _policy_fields(event.before),
            _policy_fields(event.after),
        ),
        legacy_reason=lambda actor, row, event: event.reason,
    ),
    "change-reason": Adapter(
        "Saved reason",
        lambda actor, pk: _read(actor, pk, ChangeReason, f"Saved reason {pk}"),
        lambda row: {"Wording": row.text, "Active": row.active},
        lambda row: _events(row).filter(
            action__in=["lab.change_reason_added", "lab.change_reason_updated"]
        ),
    ),
}
