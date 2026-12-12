"""Each private change and its minimal audit event commit together.

The ticket lock serializes revisions and corrections. No private values or reasons
are copied into the ticket's timeline or into the general change history.
"""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils import timezone

from accounts.acting import hold_actor
from core import modules
from core.audit import record_event
from desk.models import EntryKind, RequestEntry
from desk.services import locked_staff_request
from jobs.locks import share_lock

from .models import (
    CheckKind,
    CheckMethod,
    MethodChange,
    PrivacyRequest,
    RequestAction,
    RequestPeriod,
    Verification,
)
from .permissions import can_configure, lock_ticket, lock_worker, request_kind

_SETUP_LOCK = 0x5052_5659  # PRVY. Setup may have no row yet.
STALE = "This record changed. Reload the page and check the latest details."


def _lock_setup(actor):
    current = hold_actor(actor)
    modules.lock_enabled("privacy")
    if current is None or not can_configure(current):
        raise PermissionDenied
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_SETUP_LOCK])
    return current


def _reason(reason):
    reason = (reason or "").strip()
    if not reason or len(reason) > 500:
        raise ValidationError("Enter a reason of up to 500 characters.")
    return reason


def _period(kind):
    return RequestPeriod.objects.filter(kind=kind).order_by("-revision").first()


@transaction.atomic
def set_period(*, actor, kind, days, expected_revision, reason):
    actor = _lock_setup(actor)
    old = _period(kind)
    if expected_revision != (old.revision if old else 0):
        raise ValidationError(STALE)
    if type(days) is not int or not 1 <= days <= 32767:
        raise ValidationError("Enter a period of 1 to 32767 calendar days.")
    if old and old.days == days:
        raise ValidationError("The response period is unchanged.")
    period = RequestPeriod(
        actor=actor, kind=kind, days=days, revision=expected_revision + 1, reason=_reason(reason)
    )
    period.full_clean()
    period.save()
    record_event(
        actor=actor,
        action="privacy.period_set",
        obj=period,
        after={"kind": kind, "days": days, "revision": period.revision},
    )
    return period


@transaction.atomic
def add_method(*, actor, kind, name):
    actor = _lock_setup(actor)
    method = CheckMethod(kind=kind, name=(name or "").strip())
    method.full_clean()
    method.save()
    record_event(actor=actor, action="privacy.method_added", obj=method, after={"kind": kind})
    return method


@transaction.atomic
def set_method_active(*, actor, method_id, is_active, expected_revision, reason):
    actor = _lock_setup(actor)
    method = CheckMethod.objects.select_for_update().filter(pk=method_id).first()
    if not method or method.revision != expected_revision:
        raise ValidationError(STALE)
    if type(is_active) is not bool or is_active == method.is_active:
        raise ValidationError("The check method is unchanged.")
    method.is_active = is_active
    method.revision += 1
    method.save(update_fields=["is_active", "revision"])
    MethodChange.objects.create(
        method=method,
        actor=actor,
        revision=method.revision,
        is_active=is_active,
        reason=_reason(reason),
    )
    record_event(
        actor=actor,
        action="privacy.method_changed",
        obj=method,
        after={"is_active": is_active, "revision": method.revision},
    )
    return method


def _record(row):
    if type(row.received_on) is not date or row.received_on > timezone.localdate():
        raise ValidationError("Enter a date received no later than today.")
    if row.extended_to is not None and (
        type(row.extended_to) is not date
        or row.extended_to <= row.original_due_on
        or not row.extension_reason
    ):
        raise ValidationError("Enter a later due date and the reason for the extension.")
    if row.extended_to is None and row.extension_reason:
        raise ValidationError("An extension reason needs a revised due date.")
    if row.decided_at and row.received_on > timezone.localdate(row.decided_at):
        raise ValidationError("The date received cannot follow the decision.")
    if row.notified_on is not None and (
        type(row.notified_on) is not date
        or not row.decided_at
        or not timezone.localdate(row.decided_at) <= row.notified_on <= timezone.localdate()
    ):
        raise ValidationError("Choose a date from the day of the decision through today.")
    row.due_on = row.extended_to or row.original_due_on
    row.full_clean()
    row.save(force_insert=True)
    record_event(
        actor=row.actor,
        action=f"privacy.request_{row.action}",
        obj=row,
        after={"revision": row.revision},
    )
    return row


@transaction.atomic
def register_request(*, actor, ticket_id, expected_revision, received_on, period_revision):
    ticket, actor = lock_ticket(actor, ticket_id, expected_revision)
    kind = request_kind(ticket)
    if not kind:
        raise ValidationError("Choose a ticket in the Privacy requests group.")
    if PrivacyRequest.objects.filter(ticket=ticket).exists():
        raise ValidationError("This ticket already has a privacy request.")
    # The setup writer waits until registration commits, even for the first period.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock_shared(%s)", [_SETUP_LOCK])
    period = _period(kind)
    if not period:
        raise ValidationError("Ask an administrator to set a response period for this request.")
    if period.revision != period_revision:
        raise ValidationError("The response period changed. Reload the page and check it.")
    return _record(
        PrivacyRequest(
            ticket=ticket,
            actor=actor,
            revision=1,
            action=RequestAction.REGISTER,
            kind=kind,
            received_on=received_on,
            days=period.days,
        )
    )


def _next(actor, ticket_id, expected_revision, action):
    ticket, current = locked_staff_request(lock_worker(actor), ticket_id)
    row = PrivacyRequest.objects.filter(ticket=ticket).order_by("-revision").first()
    if not row or row.revision != expected_revision:
        raise ValidationError(STALE)
    # Copy the previous snapshot into a new, attributed revision.
    row.pk = None
    row._state.adding = True
    row.revision += 1
    row.actor = current
    row.action = action
    row.reason = ""
    return row


@transaction.atomic
def extend_request(*, actor, ticket_id, expected_revision, extended_to, extension_reason):
    row = _next(actor, ticket_id, expected_revision, RequestAction.EXTEND)
    if row.decision or row.extended_to:
        raise ValidationError("A due date can be extended once, before the decision.")
    if not extended_to:
        raise ValidationError("Enter a revised due date.")
    row.extended_to = extended_to
    row.extension_reason = _reason(extension_reason)
    return _record(row)


@transaction.atomic
def decide_request(*, actor, ticket_id, expected_revision, decision):
    row = _next(actor, ticket_id, expected_revision, RequestAction.DECIDE)
    if row.decision:
        raise ValidationError("This request already has a decision.")
    row.decision = (decision or "").strip()
    if not row.decision:
        raise ValidationError("Enter the decision.")
    row.decided_by = row.actor
    row.decided_at = timezone.now()
    return _record(row)


@transaction.atomic
def notify_request(*, actor, ticket_id, expected_revision, notified_on):
    """Record a notification already made outside the application."""
    row = _next(actor, ticket_id, expected_revision, RequestAction.NOTIFY)
    if not row.decision or row.notified_on or not notified_on:
        raise ValidationError("Record one notification date after recording the decision.")
    row.notified_on = notified_on
    return _record(row)


@transaction.atomic
def correct_request(
    *,
    actor,
    ticket_id,
    expected_revision,
    reason,
    received_on,
    extended_to,
    extension_reason,
    decision,
    notified_on,
):
    row = _next(actor, ticket_id, expected_revision, RequestAction.CORRECT)
    row.reason = _reason(reason)
    decision = (decision or "").strip()
    extension_reason = (extension_reason or "").strip()
    if (
        bool(extended_to) != bool(row.extended_to)
        or bool(decision) != bool(row.decision)
        or bool(notified_on) != bool(row.notified_on)
    ):
        raise ValidationError("A correction cannot add or remove a step.")
    changes = {
        "received_on": received_on,
        "extended_to": extended_to,
        "extension_reason": extension_reason,
        "decision": decision,
        "notified_on": notified_on,
    }
    if all(getattr(row, field) == value for field, value in changes.items()):
        raise ValidationError("There is nothing to correct.")
    # A correction to the record does not change who made the decision or when.
    for field, value in changes.items():
        setattr(row, field, value)
    return _record(row)


@transaction.atomic
def record_verification(
    *,
    actor,
    ticket_id,
    expected_revision,
    identity_id,
    authority_id,
    contact_id=None,
    replaces_id=None,
    reason="",
):
    ticket, actor = lock_ticket(actor, ticket_id, expected_revision)
    if (
        contact_id is not None
        and not RequestEntry.objects.filter(
            request=ticket, pk=contact_id, kind=EntryKind.CONTACT
        ).exists()
    ):
        raise ValidationError("Choose a logged contact on this ticket.")
    held = share_lock(CheckMethod, [identity_id, authority_id])
    methods = dict(
        CheckMethod.objects.filter(pk__in=held, is_active=True).values_list("pk", "kind")
    )
    if (
        methods.get(identity_id) != CheckKind.IDENTITY
        or methods.get(authority_id) != CheckKind.AUTHORITY
    ):
        raise ValidationError("Choose an active method for both identity and authority.")
    if replaces_id is not None:
        old = Verification.objects.filter(
            ticket=ticket, contact_id=contact_id, pk=replaces_id, replacement=None
        ).first()
        if not old:
            raise ValidationError("Choose a current check for this ticket or contact.")
        if old.identity_id == identity_id and old.authority_id == authority_id:
            raise ValidationError("There is nothing to correct.")
        reason = _reason(reason)
    elif reason:
        raise ValidationError("Select the check being corrected.")
    check = Verification(
        actor=actor,
        ticket=ticket,
        contact_id=contact_id,
        identity_id=identity_id,
        authority_id=authority_id,
        replaces_id=replaces_id,
        reason=reason,
    )
    check.full_clean()
    check.save()
    record_event(
        actor=actor,
        action="privacy.verification_corrected" if replaces_id else "privacy.verified",
        obj=check,
    )
    return check
