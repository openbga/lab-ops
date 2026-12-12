"""Round one. The two audit lists, displayed history, and ordinary signature submissions."""

import json
import logging
import re
from datetime import UTC, date, datetime, timedelta

import pytest
from django.contrib.messages import get_messages
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import SignInEvent
from core.models import AuditEvent, SignOff
from internal_audits import services
from internal_audits.models import Finding, finding_code
from internal_audits.tests.conftest import PASSWORD, go, prepare_and_sign
from internal_audits.tests.test_pages import form_inputs, main, record, url
from nonconformance.seed import happened_at

pytestmark = pytest.mark.django_db


@pytest.fixture
def start_audit(make_audit, sup):
    services.save_settings(
        actor=sup, expected_revision=0, action_classes="Correction", other_classes="Observation"
    )

    def start(*, auditors=(), **changes):
        audit = make_audit(auditors=auditors, **changes)
        for auditor in (sup, *auditors):
            go(
                services.state_independence,
                auditor,
                audit,
                reason="The work selected is outside my responsibilities.",
            )
        return go(services.start, sup, audit, reason="The audit team is ready to begin.")

    return start


def list_rows(client, route, **params):
    response = client.get(url(route), params)
    assert response.status_code == 200
    return list(response.context["page_obj"])


def test_audit_list_counts_searches_and_limits_mine(client, start_audit, sup, aud, tech, manager):
    audit = start_audit(auditors=[aud], title="Receiving", areas="Thermometer bench")
    second = start_audit(title="Other process", manager=tech)
    with happened_at(timezone.now() - timedelta(days=3)):
        earlier = timezone.localdate() + timedelta(days=1)
        record(audit, sup, respond_by=earlier)
        withdrawn = record(audit, aud, respond_by=earlier)
        go(services.withdraw_finding, aud, audit, finding=withdrawn, reason="Repeated inspection.")
    record(audit, sup)
    prepare_and_sign(sup, second, summary="No findings.")
    go(services.acknowledge, tech, second, reason="I have reviewed the approved report.")

    client.force_login(aud)
    (row,) = list_rows(client, "list", q="thERMoMeter")
    assert row == audit
    assert (row.finding_count, row.open_finding_count, row.overdue_finding_count) == (2, 2, 1)
    assert list_rows(client, "list", q="ISO 15189") == []  # Criteria are outside the search.
    assert list_rows(client, "list", show="mine") == [audit]
    assert list_rows(client, "list", status="closed") == []
    assert list_rows(client, "list", show="closed") == [second]
    assert list_rows(client, "list", show="any", sort="status") == [audit, second]
    client.force_login(manager)
    assert list_rows(client, "list", show="mine") == [audit]
    client.force_login(tech)
    assert list_rows(client, "list", show="mine") == []


def test_finding_list_open_mine_overdue_and_all(client, start_audit, sup, aud, tech):
    audit = start_audit(auditors=[aud])
    other = start_audit(manager=tech, title="Sample transport")
    with happened_at(timezone.now() - timedelta(days=3)):
        past_due = timezone.localdate() + timedelta(days=1)
        overdue = record(audit, sup, respond_by=past_due)
        withdrawn = record(audit, aud, respond_by=past_due)
        go(services.withdraw_finding, aud, audit, finding=withdrawn, reason="Duplicate.")
    due_today = record(other, sup, respond_by=timezone.localdate())
    undated = record(audit, aud, statement="Condenser was inaccessible.")
    closed = record(audit, sup, respond_by=timezone.localdate())
    prepare_and_sign(sup, audit, summary="Inspection finished.")
    go(
        services.close_finding,
        sup,
        audit,
        finding=closed,
        note="Correction checked.",
        reason="The correction has been checked.",
    )
    client.force_login(aud)
    assert list_rows(client, "finding-list") == [overdue, due_today, undated]
    assert list_rows(client, "finding-list", show="overdue") == [overdue]
    assert list_rows(client, "finding-list", show="mine") == [overdue, undated]
    assert set(list_rows(client, "finding-list", show="any")) == {
        overdue,
        withdrawn,
        due_today,
        undated,
        closed,
    }
    assert list_rows(client, "finding-list", q="CONdENser") == [undated]
    assert list_rows(client, "finding-list", q="TraNSport") == [due_today]
    assert list_rows(client, "finding-list", q="Tubes T-1") == []  # Evidence is outside the search.


def test_finding_code_sort_groups_all_numbers_of_each_audit(client, start_audit, sup):
    earlier, later = start_audit(), start_audit()

    # A sparse fixture represents a long-running sequence without creating 100,000 rows.
    # The documented finding limit is the model's positive integer, unlike the checklist limit.
    def numbered(audit, number):
        return Finding.objects.create(
            audit=audit,
            number=number,
            recorded_by=sup,
            statement="Inspection finding.",
            finding_class="Observation",
            needs_action=False,
            evidence="Fixture log.",
            requirement="SOP-7",
        )

    first = numbered(earlier, 1)
    last = numbered(earlier, 100_003)
    other = numbered(later, 1)
    client.force_login(sup)
    rows = list_rows(client, "finding-list", sort="code")
    assert [(f.audit_id, f.number) for f in rows] == [
        (f.audit_id, f.number) for f in (first, last, other)
    ]


@pytest.mark.parametrize("route", ["list", "finding-list"])
def test_every_list_header_can_be_managed_by_the_columns_control(client, start_audit, sup, route):
    record(start_audit(), sup)
    client.force_login(sup)
    body = main(client.get(url(route)))
    head = body.split("<thead>", 1)[1].split("</thead>", 1)[0]
    headers = re.findall(r"<th\b([^>]*)>([\s\S]*?)</th>", head)
    assert headers
    unidentified = [
        re.sub("<[^>]+>", "", title).strip()
        for attrs, title in headers
        if "data-vr-col=" not in attrs
    ]
    assert unidentified == []


def test_long_finding_descriptions_remain_available_in_the_list(client, start_audit, sup):
    text = "Inspection register entry. " * 8 + "Additional finding detail."
    record(start_audit(), sup, statement=text)
    client.force_login(sup)
    body = main(client.get(url("finding-list")))
    row = body.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    assert text in row, "The finding row has no full text for a tooltip or screen reader."


@override_settings(TIME_ZONE="America/New_York")
def test_overdue_uses_the_laboratory_date_with_another_active_timezone(client, start_audit, sup):
    # 01:30 UTC on the 18th is 20:30 in the laboratory on the 17th.
    instant = datetime(2026, 11, 18, 1, 30, tzinfo=UTC)
    with happened_at(instant), timezone.override("America/New_York"):
        audit = start_audit()
        record(audit, sup, respond_by=date(2026, 11, 17))
        client.force_login(sup)
        assert list_rows(client, "finding-list", show="overdue") == []
        with timezone.override("UTC"):
            overdue = list_rows(client, "finding-list", show="overdue")
            row = list_rows(client, "list")[0]
            detail = client.get(url("detail", audit.pk))
            actual = (
                len(overdue),
                row.overdue_finding_count,
                detail.context["findings"][0].overdue,
            )
    assert actual == (0, 0, False)


def test_history_displays_both_answer_codes_and_withdrawal_reason_without_record_text(
    client, start_audit, sup, aud
):
    audit = start_audit(auditors=[aud])
    (question,) = go(
        services.add_questions,
        sup,
        audit,
        questions="Review the synthetic rack?",
        reason="Cover the planned checks.",
    )
    go(
        services.answer_question,
        sup,
        audit,
        question=question,
        answer="observation",
        note="Not recorded on worksheet A.",
        reason="Record the outcome of the inspection.",
    )
    go(
        services.answer_question,
        aud,
        audit,
        question=question,
        answer="conforming",
        note="Verified from worksheet B.",
        reason="Record the outcome of the inspection.",
    )
    finding = record(audit, aud, statement="Rack entry repeated.", question=question)
    go(services.withdraw_finding, aud, audit, finding=finding, reason="Duplicate entry.")
    client.force_login(sup)
    response = client.get(url("detail", audit.pk))
    history = response.context["history"]
    assert [entry["at"] for entry in history] == sorted(entry["at"] for entry in history)
    answers = [entry for entry in history if entry["title"] == "Question answered"]
    assert [(entry["actor"], entry["detail"]) for entry in answers] == [
        (sup, "Question 1: Observation"),
        (aud, "Question 1: Conforming"),
    ]
    assert history[-1]["reason"] == "Duplicate entry."
    assert history[-1]["detail"] == finding_code(audit.number, finding.number)
    panel = main(response).split('id="history-heading"', 1)[1]
    for entry in answers:
        assert entry["detail"] in panel
    assert "Duplicate entry." in panel
    for narrative in [audit.title, question.text, "worksheet A", "worksheet B", finding.statement]:
        assert narrative not in panel


@pytest.mark.parametrize("route", ["report", "acknowledge"])
def test_signing_passwords_stay_out_of_pages_events_redirects_and_logs(
    client, caplog, start_audit, sup, sup2, manager, route
):
    audit = start_audit()
    if route == "acknowledge":
        prepare_and_sign(sup, audit, summary="Finished review.")
    else:
        go(
            services.prepare_report,
            sup,
            audit,
            summary="Finished review.",
            reason="The team has completed its review.",
        )
    actor = manager if route == "acknowledge" else sup2
    client.force_login(actor)
    address = url(route, audit.pk)
    page = client.get(address)
    assert page.status_code == 200
    data = {**form_inputs(page), "confirm_username": actor.username}
    wrong = "synthetic-mistyped-review-passwd"
    caplog.set_level(logging.INFO)
    rejected = client.post(address, {**data, "confirm_password": wrong})
    assert rejected.status_code == 200
    assert "Incorrect password." in main(rejected)
    accepted = client.post(address, {**data, "confirm_password": PASSWORD})
    assert accepted.status_code == 302
    assert accepted.url == url("detail", audit.pk)
    assert SignOff.objects.filter(record_id=audit.pk, signed_by_id=actor.pk).exists()
    assert any(r.name == "lab_ops.request" for r in caplog.records)
    surfaces = [
        caplog.text,
        main(rejected),
        accepted.url,
        repr(dict(client.session)),
        str([str(m) for m in get_messages(accepted.wsgi_request)]),
    ]
    for model in (AuditEvent, SignInEvent, SignOff):
        surfaces.append(json.dumps(list(model.objects.values()), default=str))
    for token in (wrong, PASSWORD):
        assert not any(token in surface for surface in surfaces)


def test_withdrawn_finding_still_lists_a_record_whose_link_remains_live(client, start_audit, sup):
    audit = start_audit()
    finding = record(audit, sup)
    capa = go(
        services.open_capa,
        sup,
        audit,
        finding=finding,
        title="Recheck fixture logs",
        problem="One fixture log needs review.",
        reason="Plan corrective action.",
    )
    go(services.withdraw_finding, sup, audit, finding=finding, reason="Duplicates the first check.")
    client.force_login(sup)
    assert list_rows(client, "finding-list", show="any")[0].link_count == 1
    related = main(client.get(reverse("nonconformance:capa-detail", args=[capa.pk])))
    assert "finding withdrawn" in related
    body = main(client.get(url("detail", audit.pk)))
    section = body.split(f'id="finding-{finding.number}"', 1)[1].split("</section>", 1)[0]
    assert capa.number in section, "The withdrawn finding no longer displays its linked CAPA."


@override_settings(TIME_ZONE="America/New_York")
def test_response_date_today_in_the_laboratory_is_accepted_with_another_active_timezone(
    start_audit, sup
):
    with happened_at(datetime(2026, 11, 18, 1, 30, tzinfo=UTC)), timezone.override("UTC"):
        audit = start_audit()
        finding = record(audit, sup, finding_class="Correction", respond_by=date(2026, 11, 17))
    assert finding.respond_by == date(2026, 11, 17)


def test_both_genuine_signatures_are_shown_when_recorded_clocks_run_in_opposite_order(
    client, start_audit, sup, manager
):
    audit = start_audit()
    now = timezone.now()
    with happened_at(now + timedelta(minutes=4)):
        prepare_and_sign(sup, audit, summary="Synthetic process check finished.")
    with happened_at(now):
        go(services.acknowledge, manager, audit, reason="I have reviewed the approved report.")
    client.force_login(sup)
    page = client.get(url("detail", audit.pk))
    assert page.status_code == 200
    report = page.context["report_sign_off"]
    acknowledgement = page.context["acknowledgement"]
    assert report.signed_at > acknowledgement.signed_at
    assert report.is_intact and acknowledgement.is_intact
    body = main(page)
    assert "Signed by" in body and report.signer_username in body
    assert "Acknowledged by" in body and acknowledgement.signer_username in body
    assert "Does not match what was signed" not in body
