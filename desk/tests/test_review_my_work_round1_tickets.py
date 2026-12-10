"""Compare the ticket figures on the rendered dashboard with independent expected lists."""

import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from clients.models import PortalAccess
from core import dashboards
from core.models import DashboardSettings
from desk import services
from desk.models import ComplaintDecision, ContactDirection, ContactOutcome, EntryKind, Status
from desk.story import happened_at
from service_levels.models import RequestClock
from teams.models import ensure_default_team

from .test_contract import new_request, seen
from .test_my_work_filters import client_says, contact, lab_says, move, note, take

pytestmark = pytest.mark.django_db
DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)


@pytest.fixture
def team(agent, join):
    team = ensure_default_team()
    join(agent, team)
    return team


def dashboard_rows(client):
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    return {item.row.key: item for item in response.context["queues"]}


def check_list(client, url, *tickets):
    response = client.get(url)
    assert response.status_code == 200
    records = response.context["page_obj"]
    assert records.paginator.count == len(tickets)
    assert {ticket.pk for ticket in records} == {ticket.pk for ticket in tickets}


def check_row(client, row, *tickets, oldest=None):
    check_list(client, row.url, *tickets)
    assert row.count == len(tickets)
    assert row.oldest_at == oldest


def test_returning_to_an_assignee_resets_age_and_the_clock_parts_open_their_own_sets(
    client, agent, category, team, join, make_user
):
    other = make_user("second-worker", "technical")
    join(other, team)
    now = timezone.now()
    with happened_at(now - 6 * DAY):
        returned = new_request(agent, category, assignee=agent)
    with happened_at(now - 5 * DAY):
        take(other, returned)
    with happened_at(now - 4 * DAY):
        continuous = new_request(agent, category, assignee=agent)
        elsewhere = new_request(agent, category, assignee=other)
    with happened_at(now - 3 * DAY):
        take(agent, returned)
    for ticket, due in ((returned, now - MINUTE), (continuous, now + MINUTE), (elsewhere, now)):
        RequestClock.objects.create(
            request=ticket, first_response_due_at=due, first_response_minutes=60
        )
    client.force_login(agent)
    with happened_at(now):
        row = dashboard_rows(client)["my-open"]
        check_row(client, row, returned, continuous, oldest=now - 4 * DAY)
        parts = {part["key"]: part for part in row.parts}
        for key, ticket in (("overdue", returned), ("due_soon", continuous)):
            assert parts[key]["count"] == 1
            check_list(client, parts[key]["url"], ticket)


def test_clock_parts_use_the_time_reported_by_this_dashboard(
    client, agent, category, team, monkeypatch
):
    counted_at = timezone.now()
    ticket = new_request(agent, category, assignee=agent)
    RequestClock.objects.create(
        request=ticket,
        first_response_due_at=counted_at + timedelta(milliseconds=100),
        first_response_minutes=60,
    )
    # Advance the clock as the page starts drawing, without modifying any record.
    draw = dashboards.draw

    def draw_later(board, reading):
        with happened_at(counted_at + timedelta(milliseconds=200)):
            return draw(board, reading)

    monkeypatch.setattr(dashboards, "draw", draw_later)
    client.force_login(agent)
    with happened_at(counted_at):
        response = client.get(reverse("dashboard"))
        assert response.status_code == 200
        assert response.context["counted_at"] == counted_at
        row = next(item for item in response.context["queues"] if item.row.key == "my-open")
        parts = {part["key"]: part for part in row.parts}
        check_list(client, parts["due_soon"]["url"], ticket)
        check_list(client, parts["overdue"]["url"])
    assert {key: part["count"] for key, part in parts.items()} == {"overdue": 0, "due_soon": 1}


@pytest.mark.parametrize("days", [1, 90])
def test_waiting_cutoff_uses_latest_transition_and_whole_laboratory_days(
    client, agent, category, team, settings, days
):
    settings.TIME_ZONE = "America/New_York"
    zone = ZoneInfo(settings.TIME_ZONE)
    # Tokyo is already on the following day. The 90-day interval spans a DST change.
    now = datetime(2026, 12, 7, 23, 59, tzinfo=zone)
    boundary = datetime.combine(now.date() - days * DAY, datetime.min.time(), zone)
    DashboardSettings.objects.create(pk=1, waiting_on_client_days=days)
    with happened_at(boundary - 5 * DAY):
        before, at, after, left = [new_request(agent, category, assignee=agent) for _ in range(4)]
        for ticket in (before, at, after, left):
            move(agent, ticket, Status.WAITING_CLIENT)
    with happened_at(boundary - DAY):
        for ticket in (before, at, after, left):
            move(agent, ticket, Status.WAITING_THIRD_PARTY)
    for ticket, start in ((before, boundary - MINUTE), (at, boundary), (after, boundary + MINUTE)):
        with happened_at(start):
            move(agent, ticket, Status.WAITING_CLIENT)
    with happened_at(now), timezone.override("Asia/Tokyo"):
        client.force_login(agent)
        row = dashboard_rows(client)["waiting-on-client"]
        assert parse_qs(urlsplit(row.url).query)["waiting_before"] == [boundary.date().isoformat()]
        check_row(client, row, before, oldest=boundary - MINUTE)


def test_counted_at_dateline_names_the_laboratory_day_and_time(client, agent, settings):
    settings.TIME_ZONE = "America/New_York"
    instant = datetime(2026, 12, 8, 4, 59, tzinfo=UTC)
    with happened_at(instant), timezone.override("Asia/Tokyo"):
        client.force_login(agent)
        response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    dateline = re.search(r'<p class="vr-dateline">(.+?)</p>', response.content.decode())
    assert dateline
    displayed = strip_tags(dateline[1])
    assert "2026-12-07" in displayed and "23:59" in displayed, displayed


def test_answers_follow_contact_direction_outcome_and_entry_order(
    client, agent, category, clinic, team, clinic_portal, make_user
):
    PortalAccess.objects.create(user=clinic_portal, client=clinic, whole_organization=True)
    supervisor = make_user("timeline-reviewer", "supervisor")
    start = timezone.now() - 2 * DAY
    tied = start + DAY
    waiting = []
    with happened_at(start):
        portal_ticket = new_request(clinic_portal, category)
        take(agent, portal_ticket)
        waiting.append(portal_ticket)
        new_request(agent, category, client=clinic, assignee=agent)  # staff intake alone
    with happened_at(tied):
        for direction in ContactDirection:
            for outcome in ContactOutcome:
                ticket = new_request(agent, category, client=clinic, assignee=agent)
                if direction == ContactDirection.TO_CLIENT:
                    client_says(clinic_portal, ticket)
                contact(agent, ticket, direction, outcome)
                if direction == ContactDirection.FROM_CLIENT or outcome in (
                    ContactOutcome.NO_ANSWER,
                    ContactOutcome.MESSAGE_LEFT,
                ):
                    waiting.append(ticket)
        for lab_last in (True, False):
            ticket = new_request(agent, category, client=clinic, assignee=agent)
            if lab_last:
                client_says(clinic_portal, ticket)
                lab_says(agent, ticket)
            else:
                lab_says(agent, ticket)
                client_says(clinic_portal, ticket)
                waiting.append(ticket)
        note(agent, portal_ticket)
    client.force_login(agent)
    check_row(client, dashboard_rows(client)["waiting-for-answer"], *waiting, oldest=start)
    with happened_at(tied + MINUTE):
        reply = lab_says(agent, portal_ticket)
    check_row(client, dashboard_rows(client)["waiting-for-answer"], *waiting[1:], oldest=tied)
    services.withdraw_reply(
        actor=supervisor,
        entry=reply,
        reason="Retract example.",
        expected_revision=seen(portal_ticket),
    )
    check_row(client, dashboard_rows(client)["waiting-for-answer"], *waiting, oldest=start)
    first = portal_ticket.entries.get(kind=EntryKind.REPLY, author=clinic_portal)
    services.withdraw_reply(
        actor=supervisor,
        entry=first,
        reason="Withdraw example.",
        expected_revision=seen(portal_ticket),
    )
    check_row(client, dashboard_rows(client)["waiting-for-answer"], *waiting[1:], oldest=tied)


def test_decision_review_and_closure_move_complaints_between_their_lists(
    client, agent, team, category, make_user
):
    supervisor = make_user("complaint-reviewer", "supervisor")
    ticket = new_request(agent, category, assignee=agent)
    services.set_complaint(
        actor=agent,
        request=ticket,
        expected_revision=seen(ticket),
        is_complaint=True,
        reason="Example complaint.",
    )

    def check(mine, undecided, review):
        client.force_login(agent)
        rows = dashboard_rows(client)
        check_row(
            client,
            rows["my-open"],
            *mine,
            oldest=ticket.entries.get(event_action="created").created_at if mine else None,
        )
        check_row(
            client,
            rows["complaints-undecided"],
            *undecided,
            oldest=ticket.created_at if undecided else None,
        )
        client.force_login(supervisor)
        check_row(
            client,
            dashboard_rows(client)["complaints-review"],
            *review,
            oldest=ticket.created_at if review else None,
        )

    for status in (Status.OPEN, Status.WAITING_THIRD_PARTY, Status.WAITING_CLIENT):
        if status != Status.OPEN:
            move(agent, ticket, status)
        check([ticket], [ticket], [])
    move(agent, ticket, Status.RESOLVED, summary="Finished.")
    check([], [ticket], [])
    services.decide_complaint(
        actor=agent,
        request=ticket,
        expected_revision=seen(ticket),
        decision=ComplaintDecision.INVESTIGATE,
        rationale="Investigate example.",
    )
    check([], [], [ticket])
    services.review_complaint(
        actor=supervisor, request=ticket, expected_revision=seen(ticket), note="Reviewed example."
    )
    check([], [], [])
    move(agent, ticket, Status.CLOSED)
    check([], [], [])


def test_ticket_list_search_order_pagination_picker_and_invalid_filters(
    client, agent, category, team
):
    tickets = [
        new_request(agent, category, subject=f"Example review {i:02}", assignee=agent)
        for i in range(26)
    ]
    other = new_request(agent, category, subject="Another subject")
    move(agent, tickets[-1], Status.WAITING_CLIENT)
    client.force_login(agent)
    url = reverse("desk:request-list")
    params = {"view": "my-open", "q": " REVIEW ", "sort": "-subject", "per_page": "25"}
    result = client.get(url, {**params, "page": 2})
    assert result.status_code == 200
    records = result.context["page_obj"]
    assert (records.paginator.count, records.paginator.per_page) == (26, 25)
    assert [row.pk for row in records] == [tickets[0].pk]
    counts = {item["label"]: item["count"] for item in result.context["views"]}
    assert counts["All tickets"] == 27
    assert counts["My open"] == 26
    assert counts["Unassigned in my teams"] == counts["Waiting on client"] == 1
    check_row(client, dashboard_rows(client)["unassigned"], other, oldest=other.created_at)
    for item in result.context["views"]:
        assert client.get(item["url"]).context["page_obj"].paginator.count == item["count"]
    result = client.get(url, {**params, "status": "waiting_client", "per_page": "50"})
    assert [row.pk for row in result.context["page_obj"]] == [tickets[-1].pk]
    assert result.context["page_obj"].paginator.per_page == 50
    for invalid in ({"answer": "unknown"}, {"waiting_before": "never"}, {"complaint": "unknown"}):
        result = client.get(url, {**params, **invalid})
        assert not result.context["filter_form"].is_valid()
        assert result.context["page_obj"].paginator.count == 0
