"""Weekly desk measures and the ticket lists they open."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.http import QueryDict
from django.template.loader import render_to_string
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from desk import lists, services
from desk.models import Channel, EntryKind, Status
from desk.performance import performance
from desk.selectors import staff_requests
from desk.story import happened_at
from service_levels.models import ServiceTarget
from teams.models import Team

pytestmark = pytest.mark.django_db
# Week of the US fall clock change. Monday starts at 04:00 UTC, the next at 05:00 UTC.
BEGIN = datetime(2026, 10, 26, 4, tzinfo=UTC)
END = datetime(2026, 11, 2, 5, tzinfo=UTC)
NOW = END + timedelta(hours=1)
HOUR = timedelta(hours=1)
TICK = timedelta(microseconds=1)


@pytest.fixture
def desk(settings, agent, accessioning, category, join):
    settings.TIME_ZONE = "America/New_York"
    join(agent, accessioning, lead=True)
    ServiceTarget.objects.create(name="Example", first_response_minutes=60, resolution_minutes=60)

    def create(start, team=accessioning, kind=category, client=None):
        with happened_at(start):
            return services.create_request(
                actor=agent,
                team=team,
                category=kind,
                subject="Example request",
                client=client,
                channel=Channel.EMAIL,
                first_entry_kind=EntryKind.NOTE,
                first_entry_body="Check the collection window.",
            )

    return create


def move(ticket, moment, status=Status.RESOLVED):
    with happened_at(moment):
        return services.change_status(
            actor=ticket.created_by,
            request=ticket,
            expected_revision=ticket.revision,
            status=status,
            summary="Confirmed.",
            reason="The route changed.",
        )


def linked(user, url):
    params = QueryDict(urlsplit(url).query)
    assert lists.RequestFilter(params, user=user).is_valid()
    rows = lists.view_queryset(user, params, now=NOW)
    assert rows.count() == rows.values("pk").distinct().count()
    return set(rows.values_list("pk", flat=True))


def test_exact_times_scoped_links_and_four_week_weighting(
    agent, desk, accessioning, quality, privacy_category, make_user, join
):
    early = move(desk(BEGIN - 7 * 24 * HOUR - HOUR), BEGIN - 7 * 24 * HOUR)
    met = move(desk(BEGIN - HOUR), BEGIN)
    move(met, BEGIN + HOUR, Status.CLOSED)
    late = move(desk(END - HOUR - 2 * TICK), END - TICK)
    unanswered = desk(END - HOUR - TICK)
    desk(END - HOUR)  # due exactly at the start of the incomplete week
    # These are visible to the lead on the ordinary list, but not in the team's measures.
    join(agent, quality)
    outsider = move(desk(BEGIN, team=quality), BEGIN + HOUR)
    move(desk(BEGIN, kind=privacy_category), BEGIN + HOUR)
    tickets = staff_requests(agent).filter(team=accessioning)
    with timezone.override(ZoneInfo("Asia/Tokyo")):
        first, resolution, events = performance(tickets, NOW)
        last, previous, *weeks = first["figures"]
        assert len(weeks) == 8
        assert last["share"] == 50 and previous["share"] is None
        assert (weeks[-1]["top"], weeks[-1]["total"]) == (1, 3)
        assert linked(agent, last["top_url"]) == {early.pk, met.pk}
        assert linked(agent, weeks[-1]["missed_url"]) == {late.pk, unanswered.pk}
        assert linked(agent, weeks[-1]["total_url"]) == {late.pk, unanswered.pk, met.pk}
        latest = resolution["figures"][-1]
        assert latest["share"] == 50
        assert linked(agent, latest["top_url"]) == {met.pk}
        assert linked(agent, latest["missed_url"]) == {late.pk}
        assert linked(agent, latest["total_url"]) == {late.pk, met.pk}
        assert events["figures"][-1]["share"] == 0  # closing isn't reopening
        supervisor = make_user("supervisor", "supervisor")
        all_teams = performance(staff_requests(supervisor), NOW)[0]
        assert linked(supervisor, all_teams["figures"][-1]["top_url"]) == {met.pk, outsider.pk}
        assert not linked(make_user("worker", "technical"), last["total_url"])


def test_status_changes_count_individually_and_latest_resolution_moves(agent, desk):
    ticket = move(desk(BEGIN - 2 * HOUR), BEGIN - HOUR)
    ticket = move(ticket, BEGIN, Status.OPEN)
    ticket = move(ticket, BEGIN + HOUR)
    ticket = move(ticket, BEGIN + 2 * HOUR, Status.WAITING_CLIENT)
    ticket = move(ticket, BEGIN + 3 * HOUR)
    ticket = move(ticket, BEGIN + 4 * HOUR, Status.WAITING_THIRD_PARTY)
    ticket = move(ticket, END)  # latest resolution falls in the incomplete week
    _, resolution, events = performance(staff_requests(agent), NOW)
    assert resolution["figures"][0]["share"] is None
    assert not linked(agent, resolution["figures"][0]["total_url"])
    last = events["figures"][-1]
    assert (last["top"], last["total"], last["share"]) == (3, 2, Decimal("150"))
    assert linked(agent, last["top_url"]) == linked(agent, last["total_url"]) == {ticket.pk}
    assert linked(agent, events["figures"][-2]["total_url"]) == {ticket.pk}


def test_duplicate_closure_counts_each_resolution_once_on_its_original_date(agent, desk, clinic):
    continuing = desk(BEGIN, client=clinic)
    opened = desk(BEGIN, client=clinic)
    resolved = move(desk(BEGIN - 2 * HOUR, client=clinic), BEGIN - HOUR)
    for ticket in (opened, resolved):
        continuing.refresh_from_db()
        with happened_at(BEGIN + HOUR):
            services.mark_duplicate(
                actor=agent,
                request=ticket,
                expected_revision=ticket.revision,
                continuing=continuing,
                continuing_revision=continuing.revision,
                reason="Received through two channels.",
            )

    first, resolved_counts, events = performance(staff_requests(agent), NOW)
    for series in (first, resolved_counts, events):
        last = series["figures"][-1]
        assert linked(agent, last["total_url"]) == (
            {opened.pk, continuing.pk} if series is first else {opened.pk}
        )
        assert linked(agent, series["figures"][-2]["total_url"]) == {resolved.pk}
    assert events["figures"][-1]["total"] == 1
    assert linked(agent, first["figures"][-1]["top_url"]) == {opened.pk}


def test_no_target_and_no_denominator(agent, desk):
    ticket = move(desk(BEGIN - 2 * HOUR), BEGIN - HOUR)
    move(ticket, BEGIN, Status.OPEN)
    ServiceTarget.objects.update(is_active=False)
    move(move(desk(BEGIN), BEGIN + HOUR), BEGIN + 2 * HOUR, Status.OPEN)
    measures = performance(staff_requests(agent), NOW)
    last = measures[2]["figures"][-1]
    assert (last["top"], last["total"], last["share"]) == (1, 0, None)
    assert linked(agent, last["top_url"]) == {ticket.pk}
    assert not linked(agent, last["total_url"])
    assert all(measure["figures"][-1]["share"] is None for measure in measures)
    html = render_to_string("core/desk_performance.html", {"performance": measures})
    assert html.count('data-week="') == 24 and html.count("<table ") == 3
    assert 'data-share=""' in html and "No share" in html


def test_fixed_three_grouped_reads_and_isolated_failure(agent, desk, monkeypatch, caplog):
    for index in range(12):
        team = Team.objects.create(slug=f"team-{index}", name=f"Team {index}")
        move(desk(BEGIN, team=team), BEGIN + HOUR)
    tickets = staff_requests(agent)
    with CaptureQueriesContext(connection) as reads:
        metrics = performance(tickets, NOW)
    assert sum(query["sql"].startswith("SELECT") for query in reads) == 3
    assert all(metric["figures"][-1]["total"] == 12 for metric in metrics)

    def failed(*args):
        raise ValueError("private example")

    monkeypatch.setattr("desk.performance.resolution_result", failed)
    response, resolution, reopened = performance(tickets, NOW)
    assert "figures" not in resolution
    assert response["figures"] and reopened["figures"]
    assert "private example" not in caplog.text


@pytest.mark.parametrize("prefix", ["response_due", "resolved", "reopened"])
def test_reversed_dates_refuse_all_tickets(agent, desk, prefix):
    move(desk(BEGIN), BEGIN + HOUR)
    params = {"view": "all", f"{prefix}_from": "2026-10-31", f"{prefix}_to": "2026-10-30"}
    assert f"{prefix}_to" in lists.RequestFilter(params, user=agent).errors
    assert not lists.view_queryset(agent, params).exists()


def test_single_week_and_gaps_are_readable_before_the_chart_loads(agent, desk):
    move(desk(BEGIN), BEGIN + HOUR)
    measures = performance(staff_requests(agent), NOW)
    html = render_to_string("core/desk_performance.html", {"performance": measures})
    # Two clock successes and zero reopenings. No other point, including either comparison,
    # should be interpolated as a weekly zero.
    assert html.count('data-share=""') == 21
    assert html.count('data-share="100.0000"') == 2
    assert html.count('data-share="0.0000"') == 1
    assert html.count('hidden aria-hidden="true"') == 3
    assert html.count('<th scope="row"') == 30
    assert html.count('href="') == 80
    assert "100%" in html and "0%" in html


def test_demonstration_weeks_have_targeted_work_for_the_lead(monkeypatch):
    from accounts.models import User
    from desk.tests.test_story import seed

    seed(monkeypatch, NOW)
    lead = User.objects.get(username="demo_technical")
    tickets = staff_requests(lead).filter(
        team__memberships__user=lead, team__memberships__is_lead=True
    )
    measures = performance(tickets, NOW)
    for measure in measures:
        assert all(row["total"] for row in measure["figures"])
        assert len({row["share"] for row in measure["figures"][2:]}) > 1
    for row in measures[2]["figures"][2:]:
        assert row["top"] and linked(lead, row["top_url"])
