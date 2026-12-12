"""Attempt committed webhook deliveries. A retry always uses the original event id."""

from collections import Counter
from time import monotonic

from django.db import OperationalError, connection, transaction
from django.db.models import F, Window
from django.db.models.functions import RowNumber
from django.utils import timezone

from accounts.acting import try_hold_access
from accounts.models import User
from inbound.services import eligible, lock_system, machine_account
from jobs.locks import is_lock_unavailable, share_lock
from jobs.outbox import BUSY_DELAY, LOCK_WAIT, MAX_ATTEMPTS, RETRY_DELAYS, STOP_AFTER_FAILURES

from . import quality, tickets
from .destinations import DeliveryFailure, current, deliver
from .models import Delivery, DeliveryAttempt, Error, State, Subscription

SEND_BATCH = 100
SWEEP_SECONDS = 30


def deliver_due(now=None):
    """Visit subscriptions in rounds so a backlog or outage cannot use every slot."""
    now = now or timezone.now()
    deadline = monotonic() + SWEEP_SECONDS
    due = Delivery.objects.filter(state=State.WAITING, next_attempt_at__lte=now)
    batch = (
        due.alias(
            position=Window(
                RowNumber(), partition_by=F("subscription_id"), order_by=["next_attempt_at", "pk"]
            )
        )
        .order_by("position", "next_attempt_at", "pk")
        .values_list("pk", "subscription_id")[:SEND_BATCH]
    )
    counts = Counter(sent=0, retrying=0, failed=0, not_sent=0)
    failures = Counter()
    for pk, subscription_id in batch:
        if monotonic() >= deadline:
            break
        if failures[subscription_id] >= STOP_AFTER_FAILURES:
            continue
        outcome = _attempt(pk, now)
        if outcome is None:
            continue
        counts[outcome] += 1
        if outcome in ("retrying", "failed"):
            failures[subscription_id] += 1
        elif outcome == "sent":
            failures[subscription_id] = 0
    if batch and (remaining := due.count()):
        counts["still_due"] = remaining
    return dict(counts)


def _permitted(delivery):
    # As for inbound calls, hold both access gates before reading the live policy.
    if not try_hold_access([delivery.account_id]):
        return None
    lock_system(delivery.system_id, shared=True)
    share_lock(User, [delivery.account_id], nowait=True)
    share_lock(Subscription, [delivery.subscription_id], nowait=True)
    subscription = Subscription.objects.select_related(
        "connection__system", "connection__account"
    ).get(pk=delivery.subscription_id)
    connected = subscription.connection
    if not (
        connected.system_id == delivery.system_id
        and connected.account_id == delivery.account_id
        and eligible(connected.system)
        and subscription.revision == delivery.subscription_revision
        and delivery.event in subscription.events
        and current(subscription)
        and machine_account(connected.account)
    ):
        return False
    delivery.subscription = subscription
    if delivery.ticket_id is not None:
        return tickets.permitted(delivery)
    return quality.permitted(delivery)


@transaction.atomic(durable=True)
def _attempt(pk, now):
    # Reserve both writes before sending so database maintenance waits for us.
    with connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_WAIT}'")
        tables = [connection.ops.quote_name(m._meta.db_table) for m in (Delivery, DeliveryAttempt)]
        cursor.execute(f"LOCK TABLE {', '.join(tables)} IN ROW EXCLUSIVE MODE")
    delivery = (
        Delivery.objects.select_for_update(of=("self",), skip_locked=True)
        .annotate(
            system_id=F("subscription__connection__system_id"),
            account_id=F("subscription__connection__account_id"),
        )
        .filter(pk=pk, state=State.WAITING, next_attempt_at__lte=now)
        .first()
    )
    if delivery is None:
        return None
    try:
        # A busy policy row rolls back just the checks. Keep the delivery locked.
        with transaction.atomic():
            permitted = _permitted(delivery)
    except OperationalError as exc:
        if not is_lock_unavailable(exc):
            raise
        permitted = None
    if permitted is None:
        delivery.next_attempt_at = max(now, timezone.now()) + BUSY_DELAY
        delivery.save(update_fields=["next_attempt_at"])
        return "busy"
    if not permitted:
        delivery.state = State.NOT_SENT
        delivery.last_error = ""
        delivery.save(update_fields=["state", "last_error"])
        return "not_sent"

    try:
        deliver(delivery)
    except DeliveryFailure as exc:
        error = exc.code if exc.code in Error.values else Error.UNAVAILABLE
    else:
        error = ""
    return _record(delivery, error, max(now, timezone.now()))


def _record(delivery, error, at):
    delivery.attempts += 1
    delivery.last_attempt_at = at
    delivery.last_error = error
    if not error:
        delivery.sent_at = at
        delivery.state = State.SENT
        outcome = "sent"
    elif delivery.attempts >= MAX_ATTEMPTS:
        delivery.state = State.FAILED
        outcome = "failed"
    else:
        delivery.next_attempt_at = at + RETRY_DELAYS[delivery.attempts - 1]
        outcome = "retrying"
    delivery.save(
        update_fields=[
            "state",
            "attempts",
            "last_attempt_at",
            "last_error",
            "sent_at",
            "next_attempt_at",
        ]
    )
    DeliveryAttempt.objects.create(
        delivery=delivery,
        attempt=delivery.attempts,
        attempted_at=at,
        state=delivery.state,
        error=error,
    )
    return outcome
