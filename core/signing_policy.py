"""The laboratory's signing requirements. A shared lock includes the unsaved, initial policy."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from accounts.acting import hold_actor
from accounts.roles import has_role

from . import history as revisions
from .audit import record_event
from .models import DEFAULT_INDEPENDENT as DEFAULT_INDEPENDENT
from .models import AuditEvent, SigningPolicy

POLICY_LOCK = (19575, 0)
ACTION = "lab.signing_policy_changed"
FAILURE_LIMIT_MIN, FAILURE_LIMIT_MAX = 1, 100
REFUSAL_MINUTES_MIN, REFUSAL_MINUTES_MAX = 1, 1440

KIND_LABELS = {
    "ticket_approval": "Ticket approval decision",
    "change_approval": "Change approval",
    "document_approval": "Document approval or return",
    "document_review": "Document review",
    "document_reading": "Document reading acknowledgement",
    "staff_declaration": "Staff declaration",
    "checklist_run": "Checklist run",
    "nc_closing": "Nonconformance closing",
    "proficiency_analyst": "Proficiency testing analyst attestation",
    "proficiency_director": "Proficiency testing director attestation",
    "capa_plan": "CAPA plan approval or return",
    "capa_closing": "CAPA closing",
    "capa_verification": "CAPA action verification or return",
    "audit_report": "Internal audit report",
    "audit_acknowledgement": "Internal audit report acknowledgement",
    "audit_programme": "Audit programme approval",
    "eval_plan": "Evaluation plan approval",
    "eval_release": "Software release decision",
    "eval_review": "Software review",
    "audit_review": "Audit review",
    "access_review": "Access review",
}

# Audit and access reviews sign a live reading with no separate preparer.
# Staff declarations can only be signed by the person making the declaration.
# Only the assigned analyst signs their own participation. A different person
# must always sign the director review, regardless of the policy.
INDEPENDENCE_CHOICES = {
    kind: label
    for kind, label in KIND_LABELS.items()
    if kind
    not in (
        "audit_review",
        "access_review",
        "proficiency_analyst",
        "proficiency_director",
        "staff_declaration",
    )
}


def policy():
    return SigningPolicy.objects.filter(pk=1).first() or SigningPolicy(pk=1)


def is_independent(kind):
    return kind in policy().independent_kinds


def can_manage(user):
    return has_role(user, "admin")


def values(current):
    return {
        "require_totp": current.require_totp,
        "failure_limit": current.failure_limit,
        "refusal_minutes": current.refusal_minutes,
        "independent_kinds": list(current.independent_kinds),
    }


def _clean(new):
    if set(new) != set(values(SigningPolicy())):
        raise ValidationError("Supply every part of the signing policy.")
    errors = {}
    if type(new["require_totp"]) is not bool:
        errors["require_totp"] = "Choose yes or no."
    for key, low, high in (
        ("failure_limit", FAILURE_LIMIT_MIN, FAILURE_LIMIT_MAX),
        ("refusal_minutes", REFUSAL_MINUTES_MIN, REFUSAL_MINUTES_MAX),
    ):
        if type(new[key]) is not int or not low <= new[key] <= high:
            errors[key] = f"Enter a whole number from {low} to {high}."
    kinds = new["independent_kinds"]
    if not isinstance(kinds, list | tuple | set) or not all(
        isinstance(kind, str) and kind in INDEPENDENCE_CHOICES for kind in kinds
    ):
        errors["independent_kinds"] = "Choose from the listed signatures."
    if errors:
        raise ValidationError(errors)
    return {**new, "independent_kinds": [key for key in INDEPENDENCE_CHOICES if key in kinds]}


def hold_policy(*, writing=False):
    if not connection.in_atomic_block:
        raise RuntimeError("Hold the signing policy inside a transaction.")
    with connection.cursor() as cursor:
        lock = "pg_advisory_xact_lock" if writing else "pg_advisory_xact_lock_shared"
        cursor.execute(f"SELECT {lock}(%s, %s)", POLICY_LOCK)
    return policy()


@transaction.atomic
@revisions.change
def save_policy(*, actor, new, expected_revision, reason):
    current = hold_actor(actor)
    if current is None or not can_manage(current):
        raise PermissionDenied("Your role does not permit this action.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "Give a reason for the change."})
    stored = hold_policy(writing=True)
    if type(expected_revision) is not int or expected_revision != stored.revision:
        raise ValidationError(
            "The signing policy changed after you opened this form. Reload and compare it "
            "before saving again."
        )
    after = _clean(new)
    before = values(stored)
    if before == after:
        return stored, False
    revisions.track("signing-policy", stored, created=not stored.revision)
    for name, value in after.items():
        setattr(stored, name, value)
    stored.revision += 1
    stored.save()
    record_event(
        actor=current,
        action=ACTION,
        obj=stored,
        before={**before, "revision": expected_revision},
        after={**after, "revision": stored.revision},
        reason=reason,
    )
    return stored, True


def history(limit=20):
    return (
        AuditEvent.objects.filter(action=ACTION)
        .select_related("actor")
        .order_by("-occurred_at")[:limit]
    )
