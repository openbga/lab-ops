"""Clock and calendar boundaries on My work, the ticket picker, the list and its neighbours."""

from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse
from django.utils import timezone

from core import dashboards
from desk import lists, saved_views, views
from desk.models import Status, ViewSharing
from desk.story import happened_at
from service_levels.models import RequestClock
from teams.models import ensure_default_team

from .test_contract import new_request
from .test_my_work_filters import move
from .test_review_queue_way_back import detail, link

pytestmark = pytest.mark.django_db

QUEUE = "desk:request-list"
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
SECOND = timedelta(seconds=1)


def clock(ticket, **fields):
    return RequestClock.objects.create(request=ticket, **fields)


def queue(client, **params):
    response = client.get(reverse(QUEUE), params)
    assert response.status_code == 200
    assert response.context["filter_form"].is_valid()
    return response


def row_ids(response):
    return [item.pk for item in response.context["page_obj"]]


def counts(response):
    return {item["label"]: item["count"] for item in response.context["views"]}


def test_dashboard_deadlines_and_client_wait_stay_on_the_displayed_side_of_midnight(
    client, agent, category, join, settings, monkeypatch
):
    settings.TIME_ZONE = "America/New_York"
    lab = ZoneInfo(settings.TIME_ZONE)
    # Both an SLA deadline and a seven-day wait expire before drawing finishes.
    before = datetime(2026, 12, 8, 4, 59, 59, tzinfo=UTC)
    after = before + 2 * SECOND
    join(agent, ensure_default_team())
    with happened_at(before - 10 * DAY):
        previous, boundary, due, soon_edge = [
            new_request(agent, category, assignee=agent) for _ in range(4)
        ]
    with happened_at(datetime(2026, 11, 29, 23, 59, tzinfo=lab)):
        move(agent, previous, Status.WAITING_CLIENT)
    with happened_at(datetime(2026, 11, 30, 0, 0, tzinfo=lab)):
        move(agent, boundary, Status.WAITING_CLIENT)
    clock(due, first_response_due_at=before + SECOND, first_response_minutes=60)
    clock(soon_edge, resolution_due_at=before + HOUR, resolution_minutes=60)
    draw = dashboards.draw

    def draw_after_midnight(board, reading):
        with happened_at(after):
            return draw(board, reading)

    monkeypatch.setattr(dashboards, "draw", draw_after_midnight)
    client.force_login(agent)
    with happened_at(before), timezone.override("Asia/Tokyo"):
        response = client.get(reverse("dashboard"))
        assert response.status_code == 200 and response.context["counted_at"] == before
        rows = {row.row.key: row for row in response.context["queues"]}
        waiting = rows["waiting-on-client"]
        assert waiting.params["waiting_before"] == "2026-11-30"
        assert waiting.count == 1
        assert row_ids(client.get(waiting.url)) == [previous.pk]
        parts = {part["key"]: part for part in rows["my-open"].parts}
        assert [parts["overdue"]["count"], parts["due_soon"]["count"]] == [0, 1]
        assert row_ids(client.get(parts["due_soon"]["url"])) == [due.pk]
    with happened_at(after):
        # Separate visits now have their own day and clock state.
        rows = {item.row.key: item for item in client.get(reverse("dashboard")).context["queues"]}
        assert rows["waiting-on-client"].count == 2
        assert rows["waiting-on-client"].params["waiting_before"] == "2026-12-01"
        assert row_ids(client.get(parts["overdue"]["url"])) == [due.pk]
        assert row_ids(client.get(parts["due_soon"]["url"])) == [soon_edge.pk]


def test_overdue_queue_and_all_clock_filter_states(client, agent, category):
    now = timezone.now()
    fields = {
        "overdue": {"first_response_due_at": now - SECOND},
        "due_soon": {"first_response_due_at": now},
        "on_track": {"first_response_due_at": now + HOUR},
        "met": {"first_response_due_at": now, "first_response_met_at": now - SECOND},
        "missed": {
            "first_response_due_at": now - HOUR,
            "first_response_met_at": now,
            "first_response_missed": True,
        },
        "paused": {"resolution_due_at": now - SECOND, "paused_since": now - HOUR},
        "none": {},
    }
    tickets = {}
    for state, shape in fields.items():
        ticket = new_request(agent, category, subject=state)
        tickets[state] = ticket
        if shape:
            clock(ticket, first_response_minutes=60, resolution_minutes=60, **shape)
    with happened_at(now):
        client.force_login(agent)
        for state, expected in tickets.items():
            response = queue(client, view="all", clock=state)
            assert [(item.pk, item.clock_state) for item in response.context["page_obj"]] == [
                (expected.pk, state)
            ]
            assert counts(response)["Overdue"] == 1
        assert row_ids(queue(client, view="overdue")) == [tickets["overdue"].pk]
        assert row_ids(queue(client, view="overdue", clock="due_soon")) == []


def test_selected_clock_and_rendered_state_use_one_time(client, agent, category, monkeypatch):
    start = timezone.now()
    now = start
    ticket = new_request(agent, category)
    clock(ticket, first_response_due_at=start + SECOND, first_response_minutes=60)
    filter_state = lists.filter_clock_state

    def select_then_advance(queryset, state, *args, **kwargs):
        nonlocal now
        selected = filter_state(queryset, state, *args, **kwargs)
        if state == "due_soon":
            now = start + 2 * SECOND
        return selected

    monkeypatch.setattr(lists, "filter_clock_state", select_then_advance)
    monkeypatch.setattr(timezone, "now", lambda: now)
    client.force_login(agent)
    response = queue(client, view="all", clock="due_soon")
    assert [(item.pk, item.clock_state) for item in response.context["page_obj"]] == [
        (ticket.pk, "due_soon")
    ]


@pytest.mark.parametrize(
    ("view", "label"), [("overdue", "Overdue"), ("recently-closed", "Recently closed")]
)
def test_unfiltered_view_count_and_table_agree_on_one_list_response(
    client, agent, category, monkeypatch, view, label
):
    start = timezone.now()
    now = start
    with happened_at(start - 10 * DAY):
        ticket = new_request(agent, category)
    if view == "overdue":
        clock(ticket, first_response_due_at=start + SECOND, first_response_minutes=60)
    else:
        with happened_at(start - 7 * DAY + SECOND):
            move(agent, ticket, Status.RESOLVED, summary="Finished.")
            move(agent, ticket, Status.CLOSED)
    picker = views._view_picker

    def pick_then_advance(*args, **kwargs):
        nonlocal now
        options = picker(*args, **kwargs)
        now = start + 2 * SECOND
        return options

    monkeypatch.setattr(views, "_view_picker", pick_then_advance)
    monkeypatch.setattr(timezone, "now", lambda: now)
    client.force_login(agent)
    response = queue(client, view=view)
    selected = next(item for item in response.context["views"] if item["current"])
    assert selected["label"] == label
    picker_count = selected["count"]
    table_count = response.context["page_obj"].paginator.count
    assert picker_count == table_count, f"{label}: picker {picker_count}, table {table_count}"


def test_recently_closed_includes_exactly_seven_days_ago_and_drops_it_on_the_next_visit(
    client, agent, category
):
    now = timezone.now()
    with happened_at(now - 8 * DAY):
        older, boundary, recent = [new_request(agent, category) for _ in range(3)]
    for ticket, delta in ((older, -SECOND), (boundary, timedelta(0)), (recent, SECOND)):
        with happened_at(now - 7 * DAY + delta):
            move(agent, ticket, Status.RESOLVED, summary="Complete.")
            move(agent, ticket, Status.CLOSED)
    client.force_login(agent)
    for moment, expected in ((now, [boundary.pk, recent.pk]), (now + SECOND, [recent.pk])):
        with happened_at(moment):
            response = queue(client, view="recently-closed", sort="number")
            assert row_ids(response) == expected
            assert counts(response)["Recently closed"] == len(expected)


def test_saved_clock_queue_and_its_ticket_neighbours_follow_the_filters_and_saved_order(
    client, agent, category
):
    now = timezone.now()
    # One nonmatching record sorts between the middle ticket and its next neighbour.
    tickets = {}
    for subject in ("Alpha", "Charlie", "Delta", "Echo"):
        ticket = new_request(agent, category, subject=subject)
        tickets[subject] = ticket
        due_at = now + SECOND if subject == "Charlie" else now - SECOND
        clock(ticket, first_response_due_at=due_at, first_response_minutes=60)
    saved = saved_views.create_view(
        actor=agent,
        name="Work past due",
        shared_with=ViewSharing.PRIVATE,
        params={"view": "overdue", "clock": "overdue"},
        sort="-subject",
    )
    client.force_login(agent)
    with happened_at(now):
        listing = queue(client, view="all")
        bookmark = next(
            item["url"] for item in listing.context["saved_views"] if item["view"].pk == saved.pk
        )
        result = client.get(bookmark)
        assert row_ids(result) == [tickets[name].pk for name in ("Echo", "Delta", "Alpha")]
        middle_url = link(result, detail(tickets["Delta"]))
        response = client.get(middle_url)
        assert urlsplit(response.context["previous_url"]).path == detail(tickets["Echo"])
        assert urlsplit(response.context["next_url"]).path == detail(tickets["Alpha"])
    with happened_at(now + 2 * SECOND):
        result = client.get(bookmark)
        assert row_ids(result) == [
            tickets[name].pk for name in ("Echo", "Delta", "Charlie", "Alpha")
        ]
        response = client.get(middle_url)
        assert urlsplit(response.context["previous_url"]).path == detail(tickets["Echo"])
        assert urlsplit(response.context["next_url"]).path == detail(tickets["Charlie"])
