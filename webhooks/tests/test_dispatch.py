"""Exercise the scheduled job with synthetic tickets and a local stand-in for delivery."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import Mock

import pytest
from django.contrib.auth.models import Group
from django.db import OperationalError, connection, connections, transaction
from django.utils import timezone

from accounts.models import User
from desk.models import ServiceRequest
from desk.tests.conftest import (  # noqa: F401
    accessioning,
    category,
    clinic,
    clinic_site,
    group,
)
from inbound.services import connect, lock_system
from jobs import runner
from jobs.locks import is_lock_unavailable
from jobs.models import JobOutcome, JobState
from jobs.outbox import BUSY_DELAY, MAX_ATTEMPTS, RETRY_DELAYS
from links.models import ExternalSystem
from webhooks import dispatch
from webhooks.destinations import DeliveryFailure
from webhooks.models import Delivery, DeliveryAttempt, Error, Event, State
from webhooks.services import configure

pytestmark = pytest.mark.django_db
URL = "https://receiver.example.invalid/updates"
OTHER = "https://another.example.invalid/updates"


@pytest.fixture(autouse=True)
def receiver(monkeypatch):
    send = Mock()
    monkeypatch.setattr(dispatch, "deliver", send)
    return send


@pytest.fixture
def pending(settings, clinic, clinic_site, category, accessioning):  # noqa: F811 - desk fixtures
    settings.WEBHOOK_DESTINATIONS = json.dumps(
        {"first": {"system": "desk", "url": URL}, "second": {"system": "desk", "url": OTHER}}
    )
    admin = User.objects.create_user("dispatch_admin", "admin@example.invalid")
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    system = ExternalSystem.objects.create(key="desk", name="Test desk")
    connected = connect(actor=admin, system_id=system.pk)
    connected.clients.add(clinic)
    connected.sites.add(clinic_site)
    connected.categories.add(category)
    ticket = ServiceRequest.objects.create(
        client=clinic,
        site=clinic_site,
        category=category,
        created_by=admin,
        team=accessioning,
        number="REQ-001234",
        subject="Private synthetic subject",
        channel="phone",
    )
    sub = subscribe(admin, connected, "first", URL)
    return enqueue(sub, ticket)


def subscribe(admin, connected, destination, url):
    return configure(
        actor=admin,
        connection_id=connected.pk,
        destination=destination,
        events=[Event.STATUS],
        expected_url=url,
        expected_revision=0,
        reason="Send synthetic updates",
    )


def enqueue(sub, ticket, revision=1):
    return Delivery.objects.create(
        subscription=sub,
        subscription_revision=sub.revision,
        event=Event.STATUS,
        ticket=ticket,
        revision=revision,
        number=ticket.number,
    )


def test_retries_wait_from_failure_and_keep_the_identifier(pending, receiver, monkeypatch):
    started = timezone.now()
    ended = started + timedelta(seconds=4)
    monkeypatch.setattr(timezone, "now", lambda: ended)
    receiver.side_effect = [DeliveryFailure(Error.RESPONSE), None]
    assert dispatch.deliver_due(started)["retrying"] == 1
    pending.refresh_from_db()
    assert pending.last_attempt_at == ended
    assert pending.next_attempt_at == ended + RETRY_DELAYS[0]
    assert dispatch.deliver_due(pending.next_attempt_at - timedelta(microseconds=1))["sent"] == 0
    assert dispatch.deliver_due(pending.next_attempt_at)["sent"] == 1
    assert dispatch.deliver_due(pending.next_attempt_at)["sent"] == 0
    pending.refresh_from_db()
    assert [call.args[0].event_id for call in receiver.call_args_list] == [pending.event_id] * 2
    assert pending.state == State.SENT and pending.last_error == ""
    assert pending.last_attempt_at == pending.sent_at == ended + RETRY_DELAYS[0]
    assert list(pending.history.order_by("attempt").values_list("attempt", "state", "error")) == [
        (1, State.WAITING, Error.RESPONSE),
        (2, State.SENT, ""),
    ]


def test_failure_limit_and_sanitized_job_results(pending, receiver, caplog):
    receiver.side_effect = DeliveryFailure(f"{URL} rejected {pending.ticket.subject}")
    with caplog.at_level(logging.INFO, logger="lab_ops.jobs"):
        for number in range(1, MAX_ATTEMPTS + 1):
            (result,) = runner.run(only=["send_webhooks"], now=pending.next_attempt_at)
            assert result.outcome == JobOutcome.SUCCEEDED
            assert result.counts["retrying" if number < MAX_ATTEMPTS else "failed"] == 1
            pending.refresh_from_db()
            assert pending.last_error == Error.UNAVAILABLE
            if number < MAX_ATTEMPTS:
                assert pending.next_attempt_at == pending.last_attempt_at + RETRY_DELAYS[number - 1]
    assert pending.state == State.FAILED and pending.sent_at is None
    assert pending.history.filter(error=Error.UNAVAILABLE).count() == MAX_ATTEMPTS
    assert not dispatch.deliver_due(pending.next_attempt_at)["failed"]
    assert receiver.call_count == MAX_ATTEMPTS
    visible = caplog.text + str(JobState.objects.values().get(name="send_webhooks"))
    for private in [URL, pending.ticket.subject, pending.number]:
        assert private not in visible


@pytest.mark.parametrize(
    "change", ["stop", "change", "url", "withdraw", "system", "scope", "identity"]
)
def test_retry_requires_the_original_approval(pending, receiver, settings, change):
    receiver.side_effect = DeliveryFailure(Error.CONFIGURATION)
    assert dispatch.deliver_due()["retrying"] == 1
    pending.refresh_from_db()
    sub = pending.subscription
    if change in ("stop", "change"):
        configure(
            actor=sub.changed_by,
            connection_id=sub.connection_id,
            destination=sub.destination,
            events=[] if change == "stop" else [Event.STATUS, Event.CLOSED],
            expected_url=URL,
            expected_revision=sub.revision,
            reason="Review delivery",
        )
    elif change == "url":
        settings.WEBHOOK_DESTINATIONS = settings.WEBHOOK_DESTINATIONS.replace(URL, URL + "/new")
    elif change == "withdraw":
        settings.WEBHOOK_DESTINATIONS = "{}"
    elif change == "scope":
        sub.connection.sites.clear()
    elif change == "system":
        ExternalSystem.objects.filter(pk=sub.connection.system_id).update(is_active=False)
    else:
        User.objects.filter(pk=sub.connection.account_id).update(is_machine=False)
    assert dispatch.deliver_due(pending.next_attempt_at)["not_sent"] == 1
    pending.refresh_from_db()
    assert pending.state == State.NOT_SENT and pending.last_error == ""
    assert pending.attempts == receiver.call_count == 1
    assert pending.history.get().error == Error.CONFIGURATION


def test_backlog_and_failures_do_not_block_other_receivers(pending, receiver, monkeypatch):
    first = pending.subscription
    for revision in range(2, 7):
        enqueue(first, pending.ticket, revision)
    second = subscribe(first.changed_by, first.connection, "second", OTHER)
    enqueue(second, pending.ticket)
    failure = DeliveryFailure(Error.UNAVAILABLE)
    receiver.side_effect = [failure, None, failure, failure]
    monkeypatch.setattr(dispatch, "SEND_BATCH", 5)
    assert dispatch.deliver_due() == dict(sent=1, retrying=3, failed=0, not_sent=0, still_due=3)
    assert second.deliveries.get().state == State.SENT
    assert [call.args[0].revision for call in receiver.call_args_list] == [1, 1, 2, 3]


def test_a_slow_receiver_cannot_keep_the_scheduler(pending, receiver, monkeypatch):
    enqueue(pending.subscription, pending.ticket, 2)
    times = iter([0, 1, dispatch.SWEEP_SECONDS])
    monkeypatch.setattr(dispatch, "monotonic", lambda: next(times))
    assert dispatch.deliver_due() == dict(sent=1, retrying=0, failed=0, not_sent=0, still_due=1)
    assert receiver.call_count == 1


def test_failed_history_write_rolls_back_and_reuses_the_event_id(pending, receiver, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(DeliveryAttempt.objects, "create", Mock(side_effect=RuntimeError))
        with pytest.raises(RuntimeError):
            dispatch.deliver_due()
    pending.refresh_from_db()
    assert pending.state == State.WAITING and pending.attempts == 0
    assert dispatch.deliver_due()["sent"] == 1
    assert pending.history.get().attempt == 1
    assert [call.args[0].event_id for call in receiver.call_args_list] == [pending.event_id] * 2


@pytest.mark.django_db(transaction=True)
def test_the_system_gate_holds_through_delivery(pending, receiver):
    def change(system_id):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '100ms'")
                lock_system(system_id)
        except OperationalError as exc:
            return is_lock_unavailable(exc)
        finally:
            connections.close_all()
        return False

    def send(delivery):
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(change, delivery.subscription.connection.system_id).result(timeout=5)

    receiver.side_effect = send
    assert dispatch.deliver_due()["sent"] == 1


@pytest.mark.django_db(transaction=True)
def test_an_overlapping_sweep_skips_the_locked_delivery(pending, receiver):
    def overlap():
        try:
            return dispatch.deliver_due()
        finally:
            connections.close_all()

    def send(delivery):
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(overlap).result(timeout=5)["sent"] == 0

    receiver.side_effect = send
    assert dispatch.deliver_due()["sent"] == 1
    assert receiver.call_count == pending.history.count() == 1


@pytest.mark.django_db(transaction=True)
def test_busy_scope_is_deferred_without_an_attempt(pending, receiver):
    other = connections.create_connection("default")
    now = timezone.now() + timedelta(hours=1)
    try:
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM desk_servicerequest WHERE id = %s FOR UPDATE", [pending.ticket_id]
            )
            assert dispatch.deliver_due(now)["busy"] == 1
    finally:
        other.close()
    pending.refresh_from_db()
    assert pending.attempts == receiver.call_count == pending.history.count() == 0
    assert pending.next_attempt_at == now + BUSY_DELAY
    assert dispatch.deliver_due(pending.next_attempt_at)["sent"] == 1
