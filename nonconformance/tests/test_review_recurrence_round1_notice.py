"""Regressions for recording and delivering a possible-recurrence notice on synthetic records."""

import re
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core import mail
from django.db import OperationalError, connection, transaction
from django.urls import reverse

from accounts.models import User
from core.models import AuditEvent, Lab, LabModule, UserPreference
from desk import notifications
from jobs import outbox
from jobs.actor import system_account
from jobs.locks import is_lock_unavailable
from jobs.models import Notice, NoticeStatus, NotSentReason
from nonconformance import capa_services, recurrence
from nonconformance.models import Capa, PossibleRecurrence
from nonconformance.tests.test_capa_services import ctx, helper  # noqa: F401
from nonconformance.tests.test_recurrence import (
    correct,
    decide,
    marks_of,
    raise_nc,
    reopen,
    watched,
)

pytestmark = pytest.mark.django_db
AREA = "Synthetic area 781"
TITLE = "Synthetic title 813"
LAB = "Synthetic laboratory 991"
NOTE = "Synthetic decision note 637"


@pytest.fixture
def live_watch(ctx, settings):  # noqa: F811
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.PUBLIC_URL = "https://desk.example.invalid"
    Lab.objects.update_or_create(pk=1, defaults={"name": LAB})
    return watched(ctx, specs=((AREA, "internal"),))


def pending(c):
    nc = raise_nc(c.tech, area=AREA, title=TITLE)
    [mark] = marks_of(nc)
    return nc, mark, Notice.objects.get(topic=recurrence.TOPIC, object_id=mark.pk)


def test_only_the_owner_receives_both_numbers_and_a_sign_in_link(
    live_watch, django_capture_on_commit_callbacks
):
    c = live_watch
    with django_capture_on_commit_callbacks(execute=True):
        nc, mark, notice = pending(c)
        User.objects.filter(pk=c.agent.pk).update(email="current-owner@example.invalid")
        assert not mail.outbox
    [message] = mail.outbox
    assert message.to == ["current-owner@example.invalid"]
    assert message.cc == message.bcc == []
    assert notice.recipient_id == c.agent.pk and notice.data == {}
    assert notice.events == [recurrence.EVENT] and notice.reference == c.capa.number
    for number in (c.capa.number, nc.number):
        assert number in message.body and number in message.subject
    assert recurrence.PHRASE in message.body and LAB in message.body
    [url] = re.findall(r"https?://\S+", message.body)
    parsed = urlsplit(url)
    assert (parsed.scheme, parsed.netloc, parsed.path, parsed.fragment) == (
        "https",
        "desk.example.invalid",
        reverse("account_login"),
        "",
    )
    assert parse_qs(parsed.query) == {
        "next": [reverse("nonconformance:capa-detail", args=[c.capa.pk])]
    }
    for private in (c.capa.title, c.capa.problem, AREA, TITLE, nc.description, c.tech.email):
        assert private not in message.subject + message.body
    notice.refresh_from_db()
    assert notice.status == NoticeStatus.SENT and notice.attempts == 1

    expected = {
        "possible_recurrence_id": mark.pk,
        "watch_id": c.watch.pk,
        "capa_id": c.capa.pk,
        "capa_number": c.capa.number,
        "nonconformance_id": nc.pk,
        "nonconformance_number": nc.number,
    }
    for obj, action in (
        (nc, "nonconformance.possible_recurrence"),
        (c.capa, "capa.possible_recurrence"),
    ):
        event = AuditEvent.objects.get(action=action, object_id=str(obj.pk))
        assert (event.actor_id, event.before, event.after, event.reason) == (
            c.tech.pk,
            {},
            expected,
            "The area and source match a recurrence watch.",
        )

    decide(c, mark=mark, note=NOTE)
    expected.pop("watch_id")
    expected["decision"] = "recurrence"
    for obj, action in (
        (nc, "nonconformance.recurrence_decided"),
        (c.capa, "capa.recurrence_decided"),
    ):
        event = AuditEvent.objects.get(action=action, object_id=str(obj.pk))
        assert (event.actor_id, event.before, event.after, event.reason) == (
            c.agent.pk,
            {"decision": ""},
            expected,
            NOTE,
        )


@pytest.mark.parametrize(
    "changed",
    [
        "recurrence",
        "not_recurrence",
        "transferred",
        "inactive",
        "portal",
        "role",
        "email",
        "preference",
        "module",
        "missing_mark",
        "jobs_account",
        "mail_off",
    ],
)
def test_waiting_notice_becomes_not_sent(live_watch, changed, settings):
    c = live_watch
    _, mark, notice = pending(c)
    if changed in ("recurrence", "not_recurrence"):
        decide(c, mark=mark, decision=changed)
    elif changed == "transferred":
        capa = reopen(c)
        capa_services.set_owner(
            reason="Assign someone to investigate.",
            actor=c.lead,
            capa=capa,
            expected_revision=capa.revision,
            owner=c.tech,
        )
    elif changed == "inactive":
        User.objects.filter(pk=c.agent.pk).update(is_active=False)
    elif changed == "portal":
        c.portal.groups.add(*c.agent.groups.all())
        Capa.objects.filter(pk=c.capa.pk).update(owner=c.portal)
        Notice.objects.filter(pk=notice.pk).update(recipient=c.portal)
    elif changed == "role":
        c.agent.groups.clear()
    elif changed == "email":
        User.objects.filter(pk=c.agent.pk).update(email="")
    elif changed == "preference":
        UserPreference.objects.create(user=c.agent, key=notifications.OPT_OUT_KEY, value=False)
    elif changed == "module":
        LabModule.objects.filter(key=recurrence.MODULE).update(is_enabled=False)
    elif changed == "missing_mark":
        Notice.objects.filter(pk=notice.pk).update(object_id=mark.pk + 1)
    elif changed == "jobs_account":
        jobs = system_account()
        jobs.groups.add(*c.agent.groups.all())
        User.objects.filter(pk=jobs.pk).update(is_active=True)
        Capa.objects.filter(pk=c.capa.pk).update(owner=jobs)
        Notice.objects.filter(pk=notice.pk).update(recipient=jobs)
    else:
        settings.EMAIL_BACKEND = outbox.DUMMY_BACKEND

    assert outbox.attempt(notice.pk) == "not_sent"
    notice.refresh_from_db()
    reason = NotSentReason.MAIL_OFF if changed == "mail_off" else NotSentReason.NO_LONGER_APPLIES
    assert (notice.status, notice.not_sent_reason, notice.attempts) == (
        NoticeStatus.NOT_SENT,
        reason,
        0,
    )
    assert not mail.outbox


def test_undecided_mark_keeps_its_notice_after_reopening_and_correction(live_watch):
    c = live_watch
    nc, mark, notice = pending(c)
    reopen(c)
    correct(c, nc, area="Another area")
    assert outbox.attempt(notice.pk) == "sent"
    assert mail.outbox[0].to == [c.agent.email] and marks_of(nc) == [mark]


def test_owner_as_actor_is_excluded_for_both_raising_and_correcting(live_watch):
    c = live_watch
    raised = raise_nc(c.agent, area=AREA)
    corrected = raise_nc(c.lead, area="Another area", owner=c.agent)
    correct(c, corrected, actor=c.agent, area=AREA)
    assert len(marks_of(raised)) == len(marks_of(corrected)) == 1
    assert not Notice.objects.filter(topic=recurrence.TOPIC).exists()


def test_rejected_delivery_logs_only_the_error_class_and_identifiers(
    live_watch, monkeypatch, caplog
):
    c = live_watch
    nc, _, notice = pending(c)

    def refuse(message):
        raise OSError(f"Mailbox {message.to[0]} rejected {TITLE} in {AREA}")

    monkeypatch.setattr(outbox.EmailMessage, "send", refuse)
    assert outbox.attempt(notice.pk) == "retrying"
    [line] = [entry.getMessage() for entry in caplog.records if entry.name == outbox.logger.name]
    assert c.capa.number in line and "OSError" in line
    for private in (c.agent.email, nc.title, nc.description, AREA, c.capa.title, c.capa.problem):
        assert private not in line
    notice.refresh_from_db()
    assert notice.last_error == "OSError" and notice.attempts == 1 and notice.data == {}


def test_rolling_back_a_correction_drops_its_marks_events_notices_and_delivery(
    live_watch, django_capture_on_commit_callbacks
):
    c = live_watch
    nc = raise_nc(c.tech, area="Another area")
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with transaction.atomic():
            correct(c, nc, area=AREA)
            assert len(marks_of(nc)) == 1 and Notice.objects.filter(topic=recurrence.TOPIC).exists()
            transaction.set_rollback(True)
    assert not callbacks and not marks_of(nc) and not mail.outbox
    assert not Notice.objects.filter(topic=recurrence.TOPIC).exists()
    assert not AuditEvent.objects.filter(
        action__in=["nonconformance.possible_recurrence", "capa.possible_recurrence"]
    ).exists()


@pytest.mark.django_db(transaction=True)
def test_delivery_holds_the_switch_mark_capa_recipient_and_roles(
    live_watch, module_on, monkeypatch
):
    c = live_watch
    with monkeypatch.context() as delay:
        delay.setattr(outbox, "send_now", lambda *_args, **_kwargs: {})
        _, mark, notice = pending(c)
    membership = User.groups.through.objects.get(user=c.agent)
    at_backend, release = Event(), Event()

    def pause_delivery(message):
        assert message.to == [c.agent.email]
        at_backend.set()
        assert release.wait(10)
        return 1

    def send():
        try:
            return outbox.attempt(notice.pk)
        finally:
            connection.close()

    monkeypatch.setattr(outbox.EmailMessage, "send", pause_delivery)
    with ThreadPoolExecutor(max_workers=1) as pool:
        sending = pool.submit(send)
        try:
            assert at_backend.wait(10)
            for row in (notice, module_on, mark, c.capa, c.agent, membership, membership.group):
                with pytest.raises(OperationalError) as busy, transaction.atomic():
                    type(row).objects.select_for_update(nowait=True).get(pk=row.pk)
                assert is_lock_unavailable(busy.value)
        finally:
            release.set()
        assert sending.result(timeout=10) == "sent"


@pytest.mark.django_db(transaction=True)
def test_busy_capa_defers_the_notice_without_counting_an_attempt(live_watch, monkeypatch):
    c = live_watch
    with monkeypatch.context() as delay:
        delay.setattr(outbox, "send_now", lambda *_args, **_kwargs: {})
        _, mark, notice = pending(c)

    def send():
        try:
            return outbox.attempt(notice.pk)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        Capa.objects.select_for_update().get(pk=c.capa.pk)
        assert pool.submit(send).result(timeout=10) == "busy"
        decide(c, mark=mark, note=NOTE)
    notice.refresh_from_db()
    assert (notice.status, notice.attempts, notice.last_attempt_at) == (
        NoticeStatus.WAITING,
        0,
        None,
    )
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "not_sent"
    assert not mail.outbox


@pytest.mark.django_db(transaction=True)
def test_correction_records_a_notice_when_the_current_owner_always_wants_one(
    live_watch, client, monkeypatch
):
    c = live_watch
    nc = raise_nc(c.tech, area="Another area")
    capa = reopen(c)
    client.force_login(c.agent)
    at_mark, resume = Event(), Event()
    save = PossibleRecurrence.save

    def pause_before_mark(row, *args, **kwargs):
        at_mark.set()
        assert resume.wait(15)
        return save(row, *args, **kwargs)

    def correct_area():
        try:
            correct(c, nc, actor=c.lead, area=AREA)
        finally:
            connection.close()

    def transfer():
        capa_services.set_owner(
            reason="Assign someone to investigate.",
            actor=c.lead2,
            capa=capa,
            expected_revision=capa.revision,
            owner=c.helper,
        )

    def opt_out():
        assert client.post(reverse("email-notices"), {}).status_code == 302

    def commit_while_marking(change):
        # Each change commits independently. A writer serializing with marking can finish later.
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '1s'")
                change()
        except OperationalError as error:
            if not is_lock_unavailable(error):
                raise
            return False
        return True

    monkeypatch.setattr(PossibleRecurrence, "save", pause_before_mark)
    with ThreadPoolExecutor(max_workers=1) as pool:
        correcting = pool.submit(correct_area)
        try:
            assert at_mark.wait(10)
            transferred = commit_while_marking(transfer)
            opted_out = transferred and commit_while_marking(opt_out)
        finally:
            resume.set()
        correcting.result(timeout=15)
    if not transferred:
        transfer()
    if not opted_out:
        opt_out()
    [mark] = marks_of(nc)
    assert not notifications.wants_notices(c.agent) and notifications.wants_notices(c.helper)
    owners = Notice.objects.filter(topic=recurrence.TOPIC, object_id=mark.pk).values_list(
        "recipient_id", flat=True
    )
    # Whichever operation goes first, its current owner has notifications on.
    assert list(owners) in ([c.agent.pk], [c.helper.pk])


def test_a_mark_is_kept_for_every_ineligible_owner_without_queueing_mail(live_watch):
    c = live_watch
    jobs = system_account()
    jobs.groups.add(*c.agent.groups.all())
    User.objects.filter(pk=jobs.pk).update(is_active=True)
    c.portal.groups.add(*c.agent.groups.all())
    User.objects.filter(pk=c.tech.pk).update(email="")
    User.objects.filter(pk=c.helper.pk).update(is_active=False)
    UserPreference.objects.create(user=c.agent, key=notifications.OPT_OUT_KEY, value=False)
    owners = (None, c.portal, c.no_role, jobs, c.tech, c.helper, c.agent)
    records = [raise_nc(c.lead, area="Another area") for _ in owners]
    reopen(c)
    for owner, nc in zip(owners, records, strict=True):
        Capa.objects.filter(pk=c.capa.pk).update(owner=owner)
        correct(c, nc, actor=c.lead, area=AREA)
        [mark] = marks_of(nc)
        assert not Notice.objects.filter(topic=recurrence.TOPIC, object_id=mark.pk).exists()
