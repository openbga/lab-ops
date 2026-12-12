"""A supervisor's trend notices, their outbox lifecycle and the history of reaching the rule."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from urllib.parse import parse_qs, urlsplit

import pytest
from django.conf import settings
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
from nonconformance import capa_services, services, trends
from nonconformance.models import Trend

pytestmark = pytest.mark.django_db
RULE_NAME = "Synthetic review rule 491"
AREA = "Synthetic room 867"
TITLE = "Synthetic observation 276"
DESCRIPTION = "Synthetic investigation 352"
LAB = "Synthetic Review Laboratory"
LOCMEM = "django.core.mail.backends.locmem.EmailBackend"


@pytest.fixture(autouse=True)
def delivery(settings, module_on):
    settings.EMAIL_BACKEND = LOCMEM
    settings.PUBLIC_URL = "https://desk.example.invalid"
    Lab.objects.update_or_create(pk=1, defaults={"name": LAB})


@pytest.fixture
def records(tech):
    return [
        services.raise_nonconformance(
            actor=tech,
            title=f"{TITLE} {i}",
            description=DESCRIPTION,
            source="internal",
            severity="minor",
            area=AREA,
        )
        for i in range(2)
    ]


def reach(actor):
    rule, (trend,) = trends.create_rule(
        actor=actor,
        name=RULE_NAME,
        sources=["internal"],
        grouping="area",
        period_days=7,
        threshold=2,
    )
    return rule, trend


def test_saved_rule_records_one_notice_per_eligible_supervisor(
    lead, lead2, admin, tech, agent, no_role, clinic, make_user, records
):
    admin.groups.add(*lead.groups.all())
    make_user("inactive-reviewer", "supervisor", is_active=False)
    make_user("portal-reviewer", "supervisor", client=clinic)
    no_address = make_user("addressless-reviewer", "admin")
    User.objects.filter(pk=no_address.pk).update(email="")
    opted_out = make_user("opted-out-reviewer", "admin")
    UserPreference.objects.create(user=opted_out, key=notifications.OPT_OUT_KEY, value=False)
    jobs_account = system_account()
    jobs_account.groups.add(*lead.groups.all())
    User.objects.filter(pk=jobs_account.pk).update(is_active=True)

    _, trend = reach(lead)
    rows = Notice.objects.filter(topic=trends.TOPIC).order_by("recipient_id")
    assert list(rows.values_list("recipient_id", flat=True)) == sorted([lead2.pk, admin.pk])
    for notice in rows:
        assert notice.status == NoticeStatus.WAITING
        assert (notice.object_id, notice.reference) == (trend.pk, trend.number)
        assert notice.events == ["trend_reached"] and notice.data == {}


def test_first_delivery_uses_current_address_and_only_the_trend_number(
    lead, lead2, records, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        _, trend = reach(lead)
        User.objects.filter(pk=lead2.pk).update(email="new-reviewer@example.invalid")
        assert not mail.outbox
    (message,) = mail.outbox
    assert message.to == ["new-reviewer@example.invalid"]
    assert message.cc == message.bcc == []
    assert trend.number in message.subject and trend.number in message.body
    assert LAB in message.body and trends.PHRASE in message.body
    (link,) = re.findall(r"https?://\S+", message.body)
    address = urlsplit(link)
    assert (address.scheme, address.netloc, address.path) == (
        "https",
        "desk.example.invalid",
        reverse("account_login"),
    )
    assert parse_qs(address.query) == {
        "next": [reverse("nonconformance:trend-detail", args=[trend.pk])]
    }
    assert not address.fragment
    for text in (RULE_NAME, AREA, TITLE, DESCRIPTION, *(rec.number for rec in records)):
        assert text not in message.subject + message.body
    row = Notice.objects.get(topic=trends.TOPIC)
    assert (row.status, row.attempts) == (NoticeStatus.SENT, 1)


@pytest.mark.parametrize(
    "changed",
    [
        "decision_none",
        "decision_opened",
        "decision_linked",
        "module",
        "inactive",
        "role",
        "address",
        "preference",
        "missing_trend",
        "system_account",
        "email_off",
    ],
)
def test_waiting_notice_rechecks_before_delivery(changed, lead, lead2, records, settings):
    _, trend = reach(lead)
    notice = Notice.objects.get(topic=trends.TOPIC)
    if changed == "decision_none":
        trends.record_no_capa(actor=lead, trend=trend, expected_revision=1, note="Reviewed.")
    elif changed == "decision_opened":
        trends.open_capa(
            reason="Follow up on the repeated incidents.",
            actor=lead,
            trend=trend,
            expected_revision=1,
            title=TITLE,
            problem=DESCRIPTION,
        )
    elif changed == "decision_linked":
        capa = capa_services.raise_capa(
            actor=lead, title=TITLE, problem=DESCRIPTION, origin="other"
        )
        trends.link_capa(
            reason="The existing plan addresses the trend.",
            actor=lead,
            trend=trend,
            capa=capa,
            expected_revision=1,
        )
    elif changed == "module":
        LabModule.objects.filter(key=trends.MODULE).update(is_enabled=False)
    elif changed == "inactive":
        User.objects.filter(pk=lead2.pk).update(is_active=False)
    elif changed == "role":
        lead2.groups.clear()
    elif changed == "address":
        User.objects.filter(pk=lead2.pk).update(email="")
    elif changed == "preference":
        UserPreference.objects.create(user=lead2, key=notifications.OPT_OUT_KEY, value=False)
    elif changed == "missing_trend":
        Notice.objects.filter(pk=notice.pk).update(object_id=trend.pk + 1)
    elif changed == "system_account":
        account = system_account()
        account.groups.add(*lead2.groups.all())
        User.objects.filter(pk=account.pk).update(is_active=True)
        Notice.objects.filter(pk=notice.pk).update(recipient=account)
    else:
        settings.EMAIL_BACKEND = outbox.DUMMY_BACKEND

    assert outbox.attempt(notice.pk) == "not_sent"
    notice.refresh_from_db()
    expected_reason = (
        NotSentReason.MAIL_OFF if changed == "email_off" else NotSentReason.NO_LONGER_APPLIES
    )
    assert (notice.status, notice.not_sent_reason, notice.attempts) == (
        NoticeStatus.NOT_SENT,
        expected_reason,
        0,
    )
    assert not mail.outbox


def test_retiring_a_rule_keeps_its_waiting_notice(lead, lead2, records):
    rule, trend = reach(lead)
    trends.retire_rule(actor=lead, rule=rule, expected_revision=1, reason="Replaced the rule.")
    assert outbox.attempt(Notice.objects.get(topic=trends.TOPIC).pk) == "sent"
    assert trend.number in mail.outbox[0].body


def test_failed_send_keeps_only_codes_and_identifiers_in_the_outbox_and_log(
    lead, lead2, records, monkeypatch, caplog
):
    _, trend = reach(lead)
    notice = Notice.objects.get(topic=trends.TOPIC)

    def refused(message):
        raise OSError(f"Mail refusal for {message.to[0]} in {AREA}")

    monkeypatch.setattr(outbox.EmailMessage, "send", refused)
    assert outbox.attempt(notice.pk) == "retrying"
    notice.refresh_from_db()
    assert (notice.attempts, notice.last_error) == (1, "OSError")
    assert notice.data == {} and notice.events == ["trend_reached"]
    lines = [record.getMessage() for record in caplog.records if record.name == outbox.logger.name]
    assert len(lines) == 1 and trend.number in lines[0] and "OSError" in lines[0]
    for text in (lead2.email, RULE_NAME, AREA, TITLE, DESCRIPTION, *(r.number for r in records)):
        assert text not in lines[0]


def test_reached_audit_and_decision_history_store_ids_and_the_supplied_reason(lead, tech, records):
    rule, trend = reach(lead)
    reached = AuditEvent.objects.get(action="trend.reached")
    assert reached.actor_id == lead.pk and reached.object_id == str(trend.pk)
    assert reached.after["rule_id"] == rule.pk
    assert reached.after["nonconformance_ids"] == [r.pk for r in records]
    assert reached.after["count"] == 2
    for text in (RULE_NAME, AREA, TITLE, DESCRIPTION, tech.email):
        assert text not in json.dumps([reached.before, reached.after, reached.reason])
    note = "A separate documented correction covers both observations."
    trends.record_no_capa(actor=lead, trend=trend, expected_revision=1, note=note)
    decided = AuditEvent.objects.get(action="trend.decided")
    assert (decided.before, decided.after, decided.reason, decided.actor_id) == (
        {"decision": ""},
        {"decision": "no_capa"},
        note,
        lead.pk,
    )


def test_rolled_back_rule_emits_neither_notice_nor_history(
    lead, lead2, records, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True) as callbacks, transaction.atomic():
        reach(lead)
        assert Notice.objects.filter(topic=trends.TOPIC).exists()
        transaction.set_rollback(True)
    assert not callbacks and not mail.outbox
    assert not Notice.objects.filter(topic=trends.TOPIC).exists()
    assert not AuditEvent.objects.filter(
        action__in=["trend_rule.created", "trend.reached"]
    ).exists()
    assert not Trend.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_send_holds_switch_trend_account_and_supervisor_membership_through_delivery(
    lead, lead2, records, module_on, monkeypatch
):
    # Leave the first attempt to the outbox so another connection can inspect the real send.
    with monkeypatch.context() as delayed:
        delayed.setattr(outbox, "send_now", lambda *_args, **_kwargs: {})
        _, trend = reach(lead)
    notice = Notice.objects.get(topic=trends.TOPIC)
    membership = User.groups.through.objects.get(user=lead2)
    at_backend, release = Event(), Event()

    def wait_for_checks(message):
        assert message.to == [lead2.email]
        at_backend.set()
        assert release.wait(timeout=15)
        return 1

    def send():
        try:
            return outbox.attempt(notice.pk)
        finally:
            connection.close()

    monkeypatch.setattr(outbox.EmailMessage, "send", wait_for_checks)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(send)
        try:
            assert at_backend.wait(timeout=15)
            for row in (module_on, trend, lead2, membership, membership.group, notice):
                with pytest.raises(OperationalError) as locked, transaction.atomic():
                    type(row).objects.select_for_update(nowait=True).get(pk=row.pk)
                assert is_lock_unavailable(locked.value), (row, locked.value)
        finally:
            release.set()
        assert future.result(timeout=15) == "sent"


@pytest.mark.django_db(transaction=True)
def test_sender_defers_without_counting_an_attempt_while_preference_is_being_saved(
    lead, lead2, records, monkeypatch
):
    with monkeypatch.context() as delayed:
        delayed.setattr(outbox, "send_now", lambda *_args, **_kwargs: {})
        reach(lead)
    notice = Notice.objects.get(topic=trends.TOPIC)

    def send():
        try:
            return outbox.attempt(notice.pk)
        finally:
            connection.close()

    # These are the locks taken by the Email notices form before saving its preference.
    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        notifications.lock_notice_setting(lead2.pk)
        User.objects.select_for_update(no_key=True).get(pk=lead2.pk)
        UserPreference.objects.create(user=lead2, key=notifications.OPT_OUT_KEY, value=False)
        assert pool.submit(send).result(timeout=15) == "busy"
    notice.refresh_from_db()
    assert (notice.status, notice.attempts) == (NoticeStatus.WAITING, 0)
    assert notice.last_attempt_at is None
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "not_sent"
    notice.refresh_from_db()
    assert (notice.not_sent_reason, notice.attempts) == (NotSentReason.NO_LONGER_APPLIES, 0)
    assert not mail.outbox


def test_email_setting_and_help_explain_the_trend_notices_it_disables(client, lead, lead2, records):
    client.force_login(lead2)
    url = reverse("email-notices")
    setting = client.get(url).context["form"]["enabled"]
    help_file = settings.BASE_DIR / "docs/pages/accounts/email-notices.json"
    help_text = json.loads(help_file.read_text())
    assert client.post(url, {}).status_code == 302
    reach(lead)
    assert not Notice.objects.filter(topic=trends.TOPIC, recipient=lead2).exists()
    described = {
        "checkbox": "trend" in (setting.label + " " + setting.help_text).lower(),
        "operator help": "trend"
        in json.dumps(
            [v for k, v in help_text.items() if k not in {"id", "sources", "routes"}]
        ).lower(),
    }
    assert all(described.values()), described
