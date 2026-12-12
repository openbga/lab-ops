"""Announce availability through the outbox, without sending notice or audience details."""

from collections import Counter

from django.db import OperationalError, transaction
from django.urls import reverse

from accounts.acting import try_hold_access
from accounts.models import User
from core.audit import record_event
from desk.notifications import sign_in_url
from jobs import outbox
from jobs.actor import system_account
from jobs.locks import is_lock_unavailable, share_lock

from . import selectors
from .models import Delivery, Notice, Recipient, notice_number

TOPIC = "client_notices.available"
EVENT = "client_notice_available"
BATCH = 500


def _pending(now):
    return (
        selectors.eligible_recipients(now=now)
        .filter(delivery__isnull=True)
        .exclude(user__email="")
        .order_by("pk")
    )


def _record(recipient, actor):
    message = outbox.record(
        recipient=recipient.user,
        topic=TOPIC,
        object_id=recipient.notice_id,
        reference=notice_number(recipient.notice_id),
        events=[EVENT],
    )
    delivery = Delivery.objects.create(recipient=recipient, message=message)
    record_event(
        actor=actor,
        action="client_notices.email_recorded",
        obj=delivery,
        after={"recipient_id": recipient.pk, "message_id": message.pk},
    )
    return message.pk


def schedule_for_notice(notice):
    """Called while publication holds the audience, before any other transaction can see it.

    Record even with email off so enabling it later cannot send old messages. Only posts
    already in effect have a first attempt after this commit.
    """
    due = (
        _pending(notice.posted_at)
        .filter(notice=notice)
        .select_related("user")
        .only("id", "notice_id", "user__id")
    )
    remaining = due
    while batch := list(remaining[:BATCH]):
        messages = [_record(recipient, notice.posted_by) for recipient in batch]
        outbox.send_after_commit(messages)
        if len(batch) < BATCH:
            break
        remaining = due.filter(pk__gt=batch[-1].pk)


def _hold(recipient):
    """Share the access gate, then the rows used by the portal, through commit or send."""
    if not try_hold_access([recipient.user_id]):
        raise outbox.BusyRecipient
    share_lock(Notice, [recipient.notice_id], nowait=True)
    if not selectors.hold_recipient(recipient, nowait=True):
        raise outbox.BusyRecipient


@transaction.atomic
def _queue_one(recipient, actor, now):
    _hold(recipient)
    # Serialize competing schedulers on the immutable recipient, then read the marker
    # in a fresh statement. A competing transaction may have committed since selection.
    Recipient.objects.select_for_update(nowait=True).get(pk=recipient.pk)
    if Delivery.objects.filter(recipient=recipient).exists():
        return False
    if not selectors.is_eligible(recipient, now=now) or not recipient.user.email:
        return False
    share_lock(User, [actor.pk], mode="key share", nowait=True)
    _record(recipient, actor)
    return True


def queue_client_notices(now=None):
    """Record one bounded batch for the send_notices job that follows this one."""
    counts = Counter(notices=0)
    actor = None
    for recipient in _pending(now)[:BATCH]:
        actor = actor or system_account(nowait=True)
        if actor is None:
            counts["busy"] += 1
            break
        try:
            if _queue_one(recipient, actor, now):
                counts["notices"] += 1
        except (OperationalError, outbox.BusyRecipient) as exc:
            if not isinstance(exc, outbox.BusyRecipient) and not is_lock_unavailable(exc):
                raise
            counts["busy"] += 1
    return dict(counts)


def prepare(notice):
    """Check the immutable handoff and current access on every attempt, including retries."""
    if notice.events != [EVENT]:
        return None
    recipient = Recipient.objects.filter(
        delivery__message=notice, user_id=notice.recipient_id, notice_id=notice.object_id
    ).first()
    if recipient is None:
        return None
    _hold(recipient)
    if not selectors.is_eligible(recipient) or not recipient.user.email:
        return None
    link = sign_in_url(reverse("portal:notices"))
    return outbox.Prepared(
        to=recipient.user.email,
        subject="New notice in the client portal",
        body=f"Sign in to the client portal to read a new notice.\n{link}\n",
        event=EVENT,
    )
