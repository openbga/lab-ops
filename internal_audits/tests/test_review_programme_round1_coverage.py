"""Coverage shown to staff for approved, changed and overlapping programmes."""

from datetime import UTC, date, datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from internal_audits import services
from internal_audits.tests.conftest import go
from internal_audits.tests.test_programme_coverage import begin, planned_from
from internal_audits.tests.test_programme_services import add, approve, edit, remove, update, write
from nonconformance.seed import happened_at

pytestmark = pytest.mark.django_db


def detail(client, programme):
    response = client.get(reverse("internal_audits:programme-detail", args=[programme.pk]))
    assert response.status_code == 200
    return response


def test_shared_audit_finding_counted_once_in_programme_summary(
    modules_on, aud, sup, tech, client, make_audit
):
    programme = write(sup)
    reception = add(programme, sup, area="Reception")
    labelling = add(programme, sup, area="Labelling")
    approve(programme, sup)
    audit = planned_from(make_audit, [reception, labelling], date(2027, 2, 5), auditors=[aud])
    services.save_settings(
        actor=sup, expected_revision=0, action_classes="Correction", other_classes="Observation"
    )
    begin(
        audit,
        datetime(2027, 2, 5, 18, tzinfo=UTC),
        [aud],
        sup,
        findings=[{"respond_by": date(2027, 2, 6)}],
    )
    with happened_at(datetime(2027, 2, 7, 18, tzinfo=UTC)):
        client.force_login(tech)
        response = detail(client, programme)
    assert [(r.open_findings, r.overdue_findings) for r in response.context["live_rows"]] == [
        (1, 1),
        (1, 1),
    ]
    assert response.context["open_findings"] == 1
    assert "1 finding still open in audits planned from its items." in response.content.decode()


@pytest.mark.parametrize(
    "start, expected_first_part",
    [
        (date(9999, 12, 1), (date(9999, 12, 1), date.max)),
        (date(9999, 12, 30), (date(9999, 12, 30), date(9999, 12, 30))),
    ],
    ids=["whole-month", "day-parts"],
)
def test_accepted_period_ending_on_last_supported_date_remains_readable(
    modules_on, sup, tech, client, start, expected_first_part
):
    programme = write(sup, period_from=start, period_to=date.max)
    add(programme, sup, audits_due=1 if start.day == 1 else 12)
    approve(programme, sup)
    client.force_login(tech)
    window = detail(client, programme).context["live_rows"][0].windows[0]
    assert (window.first, window.last) == expected_first_part


def test_period_and_frequency_edits_reassign_an_existing_plan(
    modules_on, sup, client, tech, make_audit
):
    programme = write(sup, period_from=date(2028, 2, 1), period_to=date(2028, 3, 31))
    item = add(programme, sup, audits_due=2)
    approve(programme, sup)
    leap = planned_from(make_audit, item, date(2028, 2, 29))
    march = planned_from(make_audit, item, date(2028, 3, 1))
    client.force_login(tech)
    row = detail(client, programme).context["live_rows"][0]
    assert [(w.first, w.last, w.audits) for w in row.windows] == [
        (date(2028, 2, 1), date(2028, 2, 29), [leap]),
        (date(2028, 3, 1), date(2028, 3, 31), [march]),
    ]
    update(
        programme,
        sup,
        period_from=date(2028, 2, 27),
        period_to=date(2028, 2, 29),
        reason="Limit this cycle to the last three days.",
    )
    edit(programme, sup, item, audits_due=12, change_reason="Review each remaining day.")
    row = detail(client, programme).context["live_rows"][0]
    assert [(w.first, w.last, w.audits) for w in row.windows] == [
        (date(2028, 2, 27), date(2028, 2, 27), []),
        (date(2028, 2, 28), date(2028, 2, 28), []),
        (date(2028, 2, 29), date(2028, 2, 29), [leap]),
    ]
    assert row.outside == [march]


def test_shared_audit_uses_each_programmes_period_and_removal(
    modules_on, sup, client, tech, make_audit
):
    first = write(sup)
    first_item = add(first, sup)
    approve(first, sup)
    second = write(sup, period_from=date(2027, 4, 1))
    second_item = add(second, sup)
    approve(second, sup)
    audit = planned_from(make_audit, [first_item, second_item], date(2027, 3, 31))
    client.force_login(tech)
    row = detail(client, first).context["live_rows"][0]
    assert row.windows[0].audits == [audit] and row.outside == []
    row = detail(client, second).context["live_rows"][0]
    assert row.outside == [audit] and all(not w.audits for w in row.windows)
    remove(first, sup, first_item)
    waiting = add(first, sup, area="New section")
    first_page = detail(client, first).context
    assert [(r.item, r.falls_due) for r in first_page["live_rows"]] == [(waiting, False)]
    removed = first_page["removed_rows"][0]
    assert removed.item == first_item and removed.audits == [audit] and not removed.falls_due
    assert detail(client, second).context["live_rows"][0].outside == [audit]


def test_lab_midnight_overrides_active_timezone_for_today_and_started_day(
    modules_on, sup, client, tech, aud, make_audit, settings
):
    settings.TIME_ZONE = "America/St_Johns"
    programme = write(sup, period_from=date(2027, 1, 31), period_to=date(2027, 2, 1))
    item = add(programme, sup, audits_due=2)
    approve(programme, sup)
    late = planned_from(make_audit, item, date(2027, 2, 1), auditors=[aud])
    with timezone.override("Asia/Tokyo"):
        before = datetime(2027, 2, 1, 3, 29, 59, tzinfo=UTC)
        after = datetime(2027, 2, 1, 3, 30, tzinfo=UTC)
        with happened_at(before):
            client.force_login(tech)
            row = detail(client, programme).context["live_rows"][0]
            assert [w.label for w in row.windows] == ["Due", "Planned"]
        begin(late, before, [aud], sup)
        with happened_at(after):
            response = detail(client, programme)
        assert response.context["today"] == date(2027, 2, 1)
        row = response.context["live_rows"][0]
        assert [(w.label, w.audits) for w in row.windows] == [("In progress", [late]), ("Due", [])]


def test_closed_and_reported_take_precedence_over_running_and_unstarted(
    modules_on, sup, client, tech, aud, manager, make_audit, make_ticket
):
    programme = write(sup)
    item = add(programme, sup, audits_due=1)
    approve(programme, sup)
    day = date(2027, 3, 3)
    at = datetime(2027, 3, 3, 18, tzinfo=UTC)
    planned_from(make_audit, item, day)
    running = planned_from(make_audit, item, day, auditors=[aud])
    begin(running, at, [aud], sup)
    reported = planned_from(make_audit, item, day, auditors=[aud])
    reported = begin(reported, at, [aud], sup, report=make_ticket)
    client.force_login(tech)
    assert detail(client, programme).context["live_rows"][0].windows[0].label == "Audited"
    assert (
        go(
            services.acknowledge, manager, reported, reason="I have reviewed the approved report."
        ).status
        == "closed"
    )
    row = detail(client, programme).context["live_rows"][0]
    assert row.windows[0].label == "Audited"
    assert {audit.status for audit in row.windows[0].audits} == {"closed", "in_progress", "planned"}
