"""Only synthetic portal users, with in-memory or disabled email."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

import pytest
from django.contrib.auth.models import Group
from django.core import mail
from django.db import DatabaseError, connections, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from client_notices import delivery, selectors, services
from client_notices.models import Acknowledgement, Delivery, Notice
from clients.models import Client, ClientSite, PortalAccess
from core.models import AuditEvent
from desk.notifications import sign_in_url
from jobs import outbox, runner
from jobs.actor import system_account, system_account_id
from jobs.models import Notice as Message
from jobs.models import NoticeStatus, NotSentReason

from .factories import post_notice

pytestmark = pytest.mark.django_db
LOCMEM = "django.core.mail.backends.locmem.EmailBackend"


@pytest.fixture(autouse=True)
def local_mail(settings):
    settings.EMAIL_BACKEND = LOCMEM
    settings.PUBLIC_URL = "https://lab.example.invalid"


@pytest.fixture
def manager():
    actor = User.objects.create_user("desk_supervisor", "desk@example.invalid")
    actor.groups.add(Group.objects.get_or_create(name="supervisor")[0])
    return actor


def _reader(username, client):
    return User.objects.create_user(username, f"{username}@example.invalid", client=client)


@pytest.fixture
def site():
    return ClientSite.objects.create(
        client=Client.objects.create(name="Example Agency"), name="West"
    )


@pytest.fixture
def grant(site):
    user = _reader("example_agency", client=site.client)
    access = PortalAccess.objects.create(user=user, client=site.client)
    access.sites.add(site)
    return access


def test_post_records_once_and_sends_only_an_authenticated_portal_link(
    manager, site, grant, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        notice = post_notice(manager, site=site)
        delivery.schedule_for_notice(notice)
        assert not mail.outbox
        assert delivery.queue_client_notices() == {"notices": 0}
    [email] = mail.outbox
    assert email.to == [grant.user.email] and not email.cc and not email.bcc
    assert email.subject == "New notice in the client portal"
    link = sign_in_url(reverse("portal:notices"))
    assert email.body == f"Sign in to the client portal to read a new notice.\n{link}\n"
    marker = Delivery.objects.get()
    message = Message.objects.get(topic=delivery.TOPIC)
    assert message.status == NoticeStatus.SENT
    assert message.data == {} and message.events == [delivery.EVENT]
    assert marker.recipient == notice.recipients.get() and marker.message == message
    assert not Acknowledgement.objects.exists()
    event = AuditEvent.objects.get(action="client_notices.email_recorded")
    assert event.actor == manager and event.object_id == str(marker.pk)
    assert event.after == {"recipient_id": marker.recipient_id, "message_id": message.pk}


def test_immediate_publication_records_every_batch_before_the_first_attempt(
    manager, grant, site, monkeypatch, django_capture_on_commit_callbacks
):
    monkeypatch.setattr(delivery, "BATCH", 1)
    second = _reader("other_desk", site.client)
    with django_capture_on_commit_callbacks(execute=True):
        post_notice(manager, client=site.client)
        assert Delivery.objects.count() == 2
        assert not mail.outbox
    assert [email.to for email in mail.outbox] == [[grant.user.email], [second.email]]


def test_post_rolls_back_with_delivery_and_audit(manager, site, grant):
    with patch.object(delivery, "record_event", side_effect=RuntimeError("audit unavailable")):
        with pytest.raises(RuntimeError, match="audit unavailable"):
            post_notice(manager, site=site)
    assert (
        not Delivery.objects.exists() and not Message.objects.filter(topic=delivery.TOPIC).exists()
    )
    assert not Notice.objects.exists() and not mail.outbox


def test_delivery_is_append_only(manager, site, grant):
    post_notice(manager, site=site)
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        Delivery.objects.all().delete()
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        Delivery.objects.update(recorded_at=timezone.now())


def test_email_off_is_terminal_even_after_email_is_enabled(settings, manager, site, grant):
    settings.EMAIL_BACKEND = outbox.DUMMY_BACKEND
    post_notice(manager, site=site)
    settings.EMAIL_BACKEND = LOCMEM
    assert delivery.queue_client_notices() == {"notices": 0}
    assert outbox.deliver_due()["sent"] == 0 and not mail.outbox
    assert Delivery.objects.get().message.not_sent_reason == NotSentReason.MAIL_OFF


def test_scheduled_job_uses_original_audience_in_batches(manager, site, grant, monkeypatch):
    second = _reader("example_office", client=site.client)
    now = timezone.now()
    due = now + timedelta(days=2)
    notice = post_notice(manager, client=site.client, starts_on=selectors.today(due))
    _reader("late_account", client=site.client)
    assert delivery.queue_client_notices(now=now) == {"notices": 0}
    assert not Delivery.objects.exists()
    monkeypatch.setattr(delivery, "BATCH", 1)
    monkeypatch.setattr(timezone, "now", lambda: due)
    for expected in (1, 1, 0):
        queued, sent = runner.run(only=["send_notices", "queue_client_notices"], now=due)
        assert queued.counts == {"notices": expected}
        assert sent.counts["sent"] == expected
    assert {tuple(m.to) for m in mail.outbox} == {(grant.user.email,), (second.email,)}
    assert Delivery.objects.filter(recipient__notice=notice).count() == 2
    assert (
        AuditEvent.objects.filter(
            action="client_notices.email_recorded", actor_id=system_account_id()
        ).count()
        == 2
    )


@pytest.mark.parametrize(
    "change",
    [
        "withdraw",
        "expired",
        "deactivated",
        "moved",
        "grant",
        "site",
        "client",
        "ended",
        "address",
        "recipient",
    ],
)
def test_attempt_rechecks_eligibility(change, manager, grant, site, monkeypatch):
    now = timezone.now()
    notice = post_notice(manager, site=site, ends_on=selectors.today(now))
    message = Delivery.objects.get().message
    if change == "withdraw":
        services.withdraw(manager, notice, reason="Office hours unchanged.")
    elif change == "expired":
        monkeypatch.setattr(timezone, "now", lambda: now + timedelta(days=2))
    elif change == "deactivated":
        User.objects.filter(pk=grant.user_id).update(is_active=False)
    elif change == "moved":
        User.objects.filter(pk=grant.user_id).update(client=Client.objects.create(name="East"))
    elif change == "grant":
        grant.sites.clear()
    elif change == "site":
        ClientSite.objects.filter(pk=site.pk).update(is_active=False)
    elif change == "client":
        Client.objects.filter(pk=site.client_id).update(is_active=False)
    elif change == "ended":
        PortalAccess.objects.filter(pk=grant.pk).update(ends_at=now - timedelta(days=1))
    elif change == "address":
        User.objects.filter(pk=grant.user_id).update(email="")
    elif change == "recipient":
        Message.objects.filter(pk=message.pk).update(recipient=_reader("other", client=site.client))
    assert outbox.attempt(message.pk) == "not_sent"
    message.refresh_from_db()
    assert message.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
    assert not mail.outbox


def test_retry_uses_current_address_and_still_checks_withdrawal(manager, grant, site):
    post_notice(manager, site=site)
    first = Delivery.objects.get().message
    second = post_notice(manager, site=site)
    with patch.object(mail.EmailMessage, "send", return_value=0):
        assert outbox.deliver_due()["retrying"] == 2
    services.withdraw(manager, second, reason="Duplicate notice.")
    User.objects.filter(pk=grant.user_id).update(email="new@example.invalid")
    counts = outbox.deliver_due(now=timezone.now() + timedelta(minutes=6))
    assert counts["sent"] == 1 and counts["not_sent"] == 1
    [email] = mail.outbox
    assert email.to == ["new@example.invalid"]
    first.refresh_from_db()
    assert first.attempts == 2 and first.status == NoticeStatus.SENT


@pytest.mark.django_db(transaction=True)
def test_concurrent_loss_of_site_access_defers_then_cancels(manager, grant, site):
    with patch.object(outbox, "send_now"):
        post_notice(manager, site=site)
    message = Delivery.objects.get().message
    other = connections.create_connection("default")
    try:
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute(
                "DELETE FROM clients_portalaccess_sites WHERE portalaccess_id = %s", [grant.pk]
            )
        assert outbox.attempt(message.pk) == "busy"
        other.commit()
    finally:
        other.close()
    message.refresh_from_db()
    assert message.attempts == 0 and not mail.outbox
    assert outbox.attempt(message.pk, now=message.next_attempt_at) == "not_sent"
    assert not mail.outbox


@pytest.mark.django_db(transaction=True)
def test_competing_jobs_that_selected_the_same_recipient_record_only_once(
    manager, grant, site, monkeypatch
):
    due = timezone.now() + timedelta(days=2)
    post_notice(manager, site=site, starts_on=selectors.today(due))
    system_account()
    both_selected = Barrier(2, timeout=10)
    queue = delivery._queue_one

    def synchronized(*args):
        both_selected.wait()
        return queue(*args)

    monkeypatch.setattr(delivery, "_queue_one", synchronized)

    def run():
        try:
            return delivery.queue_client_notices(now=due)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(run) for _ in range(2)]
        assert sum(job.result(timeout=20)["notices"] for job in jobs) == 1
    assert Delivery.objects.get().message == Message.objects.get(topic=delivery.TOPIC)
    assert AuditEvent.objects.filter(action="client_notices.email_recorded").count() == 1
    assert not mail.outbox
