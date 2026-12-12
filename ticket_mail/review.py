"""Supervisors with laboratory-wide access and the patient grant may review held mail."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.acting import hold_actor
from core.audit import record_event

from . import intake, policy
from .models import HeldMessage, Review


def _authorize(actor):
    reviewer = hold_actor(actor)
    mailbox = policy.hold()
    if reviewer is None or mailbox is None or not policy.can_review(reviewer):
        raise PermissionDenied
    return reviewer, mailbox


@transaction.atomic
def pending(actor):
    _authorize(actor)
    return (
        HeldMessage.objects.filter(review__isnull=True)
        .select_related("receipt")
        .defer("sender", "subject", "body")
        .order_by("-receipt__received_at", "-pk")
    )


@transaction.atomic
def read(*, actor, pk):
    reviewer, _ = _authorize(actor)
    message = HeldMessage.objects.select_related("receipt").get(pk=pk, review__isnull=True)
    record_event(actor=reviewer, action="ticket_mail.read", obj=message)
    return message


@transaction.atomic
def decide(*, actor, pk, release, reason):
    reviewer, mailbox = _authorize(actor)
    if not isinstance(release, bool):
        raise ValidationError("Choose whether to release or dismiss this message.")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
        raise ValidationError("Give a reason of up to 2,000 characters.")
    message = HeldMessage.objects.select_for_update().get(pk=pk)
    # The decision is a separate immutable row. Read it after any wait on the message.
    if Review.objects.filter(message=message).exists():
        raise ValidationError("This message has already been reviewed.")
    ticket = intake._release(mailbox, message) if release else None
    if not policy.can_review(reviewer):
        raise PermissionDenied
    decision = Review.objects.create(
        message=message, reviewer=reviewer, ticket=ticket, reason=reason.strip()
    )
    record_event(
        actor=reviewer,
        action="ticket_mail.released" if release else "ticket_mail.dismissed",
        obj=decision,
    )
    return decision
