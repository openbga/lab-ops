"""Independent counts checks. Create the synthetic history through the application services."""

from collections import Counter
from datetime import UTC, date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from internal_audits import services
from internal_audits.tests.conftest import go
from internal_audits.tests.test_pages import record
from internal_audits.tests.test_programme_services import add, approve, edit, remove, write
from internal_audits.tests.test_services import sign, start_audit
from nonconformance.seed import happened_at

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)
TODAY = date(2027, 2, 28)
FIRST = date(2026, 3, 1)
# Tokyo has entered March, while it is still February in the laboratory.
BEFORE_MIDNIGHT = datetime(2027, 3, 1, 4, 59, 58, tzinfo=UTC)
AFTER_MIDNIGHT = datetime(2027, 3, 1, 5, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def lab_zone(settings):
    settings.TIME_ZONE = "America/New_York"
    with timezone.override("Asia/Tokyo"):
        yield


def at_noon(day):
    return datetime(day.year, day.month, day.day, 12, tzinfo=UTC)


def configure_classes(sup, names):
    return services.save_settings(
        actor=sup,
        expected_revision=services.current_settings().revision,
        action_classes="",
        other_classes=names,
        reason="Apply the revised classification list.",
    )


def page_counts(client, reader, moment=BEFORE_MIDNIGHT):
    with happened_at(moment):
        client.force_login(reader)
        response = client.get(reverse("internal_audits:summary"))
        assert response.status_code == 200
        return response.context["counts"]


def test_programme_periods_and_all_six_states_match_the_programme_page(
    client, make_audit, sup, tech
):
    with happened_at(at_noon(date(2025, 12, 20))):
        programme = write(sup, period_from=date(2026, 1, 1), period_to=date(2027, 12, 31))
        quarters = add(programme, sup, audits_due=8)
        running = add(programme, sup, area="Records", audits_due=1)
        removed = add(programme, sup, area="Meter logs")
        approve(programme, sup)
        remove(programme, sup, removed)
        add(programme, sup, area="Waiting")
    with happened_at(at_noon(date(2026, 1, 20))):
        planned_day = date(2026, 1, 20)
        planned = make_audit(items=[quarters], planned_from=planned_day, planned_to=planned_day)
        sign(start_audit(planned, sup), sup)
    with happened_at(at_noon(TODAY)):
        start_audit(make_audit(items=[running]), sup)
        make_audit(items=[quarters], planned_from=date(2027, 5, 1), planned_to=date(2027, 5, 2))
    ends_on_first = write(sup, period_from=FIRST, period_to=FIRST)
    starts_today = write(sup, period_from=TODAY, period_to=TODAY)
    write(sup, period_from=FIRST - DAY, period_to=FIRST - DAY)
    write(sup, period_from=TODAY + DAY, period_to=TODAY + DAY)

    result = page_counts(client, tech)
    assert [entry["programme"] for entry in result["programmes"]] == [
        starts_today,
        ends_on_first,
        programme,
    ]
    row = result["programmes"][-1]
    assert [item["item"].pk for item in row["items"]] == [quarters.pk, running.pk]
    assert row["waiting"] == 1
    assert row["totals"] == {"due": 9, "by_state": [1, 1, 3, 1, 1, 2]}
    with happened_at(BEFORE_MIDNIGHT):
        response = client.get(reverse("internal_audits:programme-detail", args=[programme.pk]))
    assert response.status_code == 200
    states = ["audited", "in_progress", "overdue", "planned", "due", "later"]
    reference = {
        coverage.item.pk: Counter(part.state for part in coverage.windows)
        for coverage in response.context["rows"]
        if coverage.falls_due
    }
    assert {
        item["item"].pk: dict(zip(states, item["by_state"], strict=True)) for item in row["items"]
    } == {pk: {state: counts[state] for state in states} for pk, counts in reference.items()}


def test_month_turnover_uses_laboratory_midnight_for_starts_reports_and_findings(
    client, make_audit, sup, tech
):
    old_midnight = datetime(2026, 3, 1, 5, tzinfo=UTC)
    with happened_at(old_midnight - timedelta(days=1)):
        configure_classes(sup, "Observation")
        outside = start_audit(make_audit(), sup)
        record(outside, sup)
        crossing = start_audit(make_audit(), sup)
        record(crossing, sup)
    with happened_at(old_midnight - timedelta(seconds=5)):
        sign(outside, sup)
    with happened_at(old_midnight):
        sign(crossing, sup)
        current = start_audit(make_audit(), sup)
        record(current, sup)
    with happened_at(BEFORE_MIDNIGHT - timedelta(seconds=5)):
        sign(current, sup)

    feb = page_counts(client, tech)
    rows = {row["month"]: row for row in feb["months"]}
    assert list(rows) == [date(2027, 2, 1), date(2027, 1, 1)] + [
        date(2026, month, 1) for month in range(12, 2, -1)
    ]
    assert feb["today"] == TODAY and feb["first"] == FIRST
    assert (rows[FIRST]["started"], rows[FIRST]["reported"]) == (1, 1)
    assert rows[date(2027, 2, 1)]["reported"] == 1
    assert feb["month_totals"] == {
        "started": 1,
        "reported": 2,
        "from_programme": 0,
        "not_from_programme": 2,
    }
    assert feb["finding_totals"] == {"findings": 2, "closed": 0, "open": 2}

    march = page_counts(client, tech, AFTER_MIDNIGHT)
    assert march["today"] == TODAY + DAY
    assert march["first"] == date(2026, 4, 1)
    assert march["months"][0]["month"] == date(2027, 3, 1)
    assert march["month_totals"] == {
        "started": 0,
        "reported": 1,
        "from_programme": 0,
        "not_from_programme": 1,
    }
    assert march["finding_totals"] == {"findings": 1, "closed": 0, "open": 1}


def test_multiarea_report_after_item_rename_and_removal_and_later_finding_closure(
    client, make_audit, sup, tech
):
    with happened_at(at_noon(date(2027, 1, 2))):
        configure_classes(sup, "  Observation ")
        first, second = write(sup), write(sup)
        a = add(first, sup, area="  Intake  ")
        b = add(second, sup, area="INTAKE")
        c = add(second, sup, area="Labels")
        approve(first, sup)
        approve(second, sup)
        audit = start_audit(make_audit(items=[a, b, c]), sup)
        close_later = record(audit, sup)
        configure_classes(sup, " observation ")
        record(audit, sup, finding_class="observation")
        removed = record(audit, sup, finding_class="observation")
        go(services.withdraw_finding, sup, audit, finding=removed, reason="Recorded twice.")
        sign(audit, sup)
        stand_alone = start_audit(make_audit(), sup)
        record(stand_alone, sup, finding_class="observation")
        sign(stand_alone, sup)
    with happened_at(at_noon(date(2027, 2, 2))):
        edit(second, sup, c, area="Labelling", change_reason="Name changed.")
        remove(second, sup, c)
        go(
            services.close_finding,
            sup,
            audit,
            finding=close_later,
            note="Confirmed on review.",
            reason="The correction has been checked.",
        )

    counts = page_counts(client, tech)
    assert counts["month_totals"] == {
        "started": 2,
        "reported": 2,
        "from_programme": 1,
        "not_from_programme": 1,
    }
    assert counts["finding_totals"] == {"findings": 3, "closed": 1, "open": 2}
    assert [
        (row["key"], row["findings"], row["closed"], row["open"]) for row in counts["areas"]
    ] == [
        ("intake", 2, 1, 1),
        ("labelling", 2, 1, 1),
    ]
    # Adapted after round 1 (finding 7): the audit planned from no item is counted apart.
    assert counts["unplanned"] == {"findings": 1, "closed": 0, "open": 1}
    assert [(row["key"], row["findings"]) for row in counts["classes"]] == [("observation", 3)]
    assert all(item["item"].pk != c.pk for entry in counts["programmes"] for item in entry["items"])


def test_overdue_band_edges_include_an_older_report_and_an_unreported_audit(
    client, make_audit, sup, tech
):
    with happened_at(at_noon(FIRST - 2 * DAY)):
        configure_classes(sup, "Observation\nQuality")
        old = start_audit(make_audit(), sup)
        for days in (1, 30, 31, 90, 91):
            record(old, sup, respond_by=TODAY - days * DAY)
        sign(old, sup)
    with happened_at(at_noon(TODAY - 180 * DAY)):
        running = start_audit(make_audit(), sup)
        record(running, sup, finding_class="Quality", respond_by=TODAY - 91 * DAY)
        for due in (None, TODAY, TODAY + DAY):
            record(running, sup, respond_by=due)
        withdrew = record(running, sup, respond_by=TODAY - DAY)
        go(services.withdraw_finding, sup, running, finding=withdrew, reason="Duplicate.")
        current = start_audit(make_audit(), sup)
        closed = record(current, sup, respond_by=TODAY - 90 * DAY)
        sign(current, sup)
    with happened_at(at_noon(TODAY - DAY)):
        go(
            services.close_finding,
            sup,
            current,
            finding=closed,
            note="Confirmed.",
            reason="The correction has been checked.",
        )

    counts = page_counts(client, tech)
    assert counts["past_totals"]["by_band"] == [2, 2, 2]
    assert counts["past_totals"]["total"] == 6
    assert [(row["key"], row["by_band"]) for row in counts["past"]] == [
        ("observation", [2, 2, 1]),
        ("quality", [0, 0, 1]),
    ]
    assert counts["finding_totals"] == {"findings": 1, "closed": 1, "open": 0}


@pytest.mark.parametrize("table", ["classes", "past", "areas"])
def test_unicode_capitals_group_the_same_class_or_area_once(client, make_audit, sup, tech, table):
    # These are ordinary upper-case spellings of the same class and area names. The lab can
    # rename a class between findings, and plan one audit from the two items.
    name = "Maßabweichung"
    area = "Messstraße"
    with happened_at(at_noon(date(2027, 1, 15))):
        configure_classes(sup, name)
        programme = write(sup)
        items = [add(programme, sup, area=label) for label in (area, area.upper())]
        approve(programme, sup)
        audit = start_audit(make_audit(items=items), sup)
        record(audit, sup, finding_class=name, respond_by=TODAY - DAY)
        configure_classes(sup, name.upper())
        record(audit, sup, finding_class=name.upper(), respond_by=TODAY - DAY)
        sign(audit, sup)
    rows = page_counts(client, tech)[table]
    count_field = "total" if table == "past" else "findings"
    displayed = {row["label"]: row[count_field] for row in rows}
    assert len(displayed) == 1, f"{table} shows {displayed}"
    [(label, number)] = displayed.items()
    assert label.casefold() == (area if table == "areas" else name).casefold()
    assert number == 2


def period_help_and_coverage(client, tech, programme):
    with happened_at(BEFORE_MIDNIGHT):
        client.force_login(tech)
        response = client.get(reverse("internal_audits:summary"))
        details = client.get(reverse("internal_audits:programme-detail", args=[programme.pk]))
    assert response.status_code == details.status_code == 200
    (entry,) = response.context["counts"]["programmes"]
    (displayed,) = entry["items"]
    (coverage,) = details.context["rows"]
    description = next(
        item["description"]
        for section in response.context["page_documentation"]["sections"]
        for item in section.get("items", [])
        if item["label"] == "Audits in the period"
    )
    return displayed, coverage, description


def test_help_distinguishes_a_short_programmes_parts_from_its_planned_audits(
    client, modules_on, sup, tech
):
    programme = write(sup, period_from=TODAY, period_to=TODAY)
    add(programme, sup, audits_due=3)
    approve(programme, sup)
    displayed, coverage, description = period_help_and_coverage(client, tech, programme)
    actual = (displayed["due"], len(coverage.windows), coverage.item.audits_due)
    assert actual == (1, 1, 3)
    # A description that calls this the planned count needs to qualify it for short periods.
    assert "what the programme plans" not in description or any(
        term in description.lower()
        for term in ("one per day", "one part per day", "shorter", "at most", "fewer days")
    ), (
        "The approved item plans 3 audits. Its coverage and the summary each show 1 part. "
        f"{description}"
    )


def test_help_allows_unequal_parts_for_a_five_day_period(client, modules_on, sup, tech):
    programme = write(sup, period_from=TODAY - 4 * DAY, period_to=TODAY)
    add(programme, sup, audits_due=2)
    approve(programme, sup)
    displayed, coverage, description = period_help_and_coverage(client, tech, programme)
    lengths = [(part.last - part.first).days + 1 for part in coverage.windows]
    assert displayed["due"] == 2 and displayed["by_state"] == [0, 0, 1, 0, 1, 0]
    assert lengths == [2, 3]
    assert "otherwise equal runs of days." not in description, (
        f"The two parts on the programme page cover {lengths} days. {description}"
    )
