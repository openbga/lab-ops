"""Picker counts and table rows share the queue's reading time, including bulk redraws."""

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone

from desk import services, views
from desk.models import EntryKind, Status
from desk.story import happened_at
from service_levels.models import RequestClock
from teams.models import ensure_default_team

from .test_contract import new_request, seen
from .test_my_work_filters import move

pytestmark = pytest.mark.django_db
SECOND = timedelta(seconds=1)
DAY = timedelta(days=1)

# The indices refer to the six distinct work histories created below, in each priority group.
VIEW_MEMBERS = {
    "my-open": {0},
    "unassigned": {1},
    "my-teams": {0, 1},
    "handovers": {0},
    "waiting-client": {0},
    "waiting-third-party": {1},
    "overdue": {1},
    "complaints-review": {2},
    "resolved": {3},
    "recently-closed": {4},
    "all": {0, 1, 2, 3, 4, 5},
}


def picker(response):
    return {
        parse_qs(urlsplit(item["url"]).query)["view"][0]: item["count"]
        for item in response.context["views"]
    }


def ticking_picker(monkeypatch, start):
    """Cross both deadlines between the single count statement and the table."""
    moments = [start]
    real_count = views.queue_counts

    def count(*args, **kwargs):
        result = real_count(*args, **kwargs)
        moments.append(moments[-1] + 3 * SECOND)
        return result

    monkeypatch.setattr(views, "queue_counts", count)
    monkeypatch.setattr(timezone, "now", lambda: moments[-1])
    return moments


def add_histories(agent, category, other_team, priority, start):
    with happened_at(start - 10 * DAY):
        mine = new_request(agent, category, assignee=agent, priority=priority)
        free = new_request(agent, category, priority=priority)
        complaint = new_request(agent, category, team=other_team, priority=priority)
        resolved, boundary, old = [
            new_request(agent, category, priority=priority) for _ in range(3)
        ]
    with happened_at(start - 9 * DAY):
        move(agent, mine, Status.WAITING_CLIENT)
        move(agent, free, Status.WAITING_THIRD_PARTY)
        services.add_entry(
            actor=agent,
            request=mine,
            kind=EntryKind.NOTE,
            body="Confirm the specimen pickup before calling the clinic.",
            expected_revision=seen(mine),
            handover=True,
        )
        services.set_complaint(
            actor=agent,
            request=complaint,
            expected_revision=seen(complaint),
            is_complaint=True,
            reason="Example complaint.",
        )
        for ticket in (resolved, boundary, old):
            move(agent, ticket, Status.RESOLVED, summary="Finished.")
    for ticket, delta in ((boundary, SECOND), (old, -SECOND)):
        with happened_at(start - 7 * DAY + delta):
            move(agent, ticket, Status.CLOSED)
    # The first clock passes its deadline and the younger closure ages out during the picker.
    for ticket, due in ((mine, start + SECOND), (free, start - SECOND)):
        RequestClock.objects.create(
            request=ticket, first_response_due_at=due, first_response_minutes=60
        )
    return [mine, free, complaint, resolved, boundary, old]


@pytest.mark.parametrize("view", list(VIEW_MEMBERS))
def test_system_view_and_priority_filtered_table_while_the_clock_moves(
    client, agent, join, quality, category, monkeypatch, view
):
    join(agent, ensure_default_team())
    start = timezone.now()
    high = add_histories(agent, category, quality, "high", start)
    normal = add_histories(agent, category, quality, "normal", start)
    client.force_login(agent)
    moments = ticking_picker(monkeypatch, start)

    for priority, groups in (("", (high, normal)), ("high", (high,))):
        moments[:] = [start]
        params = {"view": view}
        if priority:
            params["priority"] = priority
        response = client.get(reverse("desk:request-list"), params)
        assert response.status_code == 200
        assert moments[-1] > start + SECOND
        expected_counts = {key: 2 * len(indices) for key, indices in VIEW_MEMBERS.items()}
        assert picker(response) == expected_counts
        assert response.context["current_view"] == view
        expected = {group[index].pk for group in groups for index in VIEW_MEMBERS[view]}
        records = response.context["page_obj"]
        assert {ticket.pk for ticket in records} == expected
        assert records.paginator.count == len(expected)
        if not priority:
            assert picker(response)[view] == records.paginator.count
        for ticket in records:
            if ticket.pk in {high[0].pk, normal[0].pk}:
                assert ticket.clock_state == "due_soon"


def test_successful_bulk_close_reads_the_redirected_queues_own_time(
    client, agent, category, monkeypatch
):
    start = timezone.now()
    with happened_at(start - 10 * DAY):
        selected = [new_request(agent, category, subject="Batch ticket") for _ in range(2)]
        another = new_request(agent, category, subject="Separate record")
        prior = new_request(agent, category)
        ticking = new_request(agent, category)
    with happened_at(start - 9 * DAY):
        for ticket in [*selected, another, prior]:
            move(agent, ticket, Status.RESOLVED, summary="Complete.")
    with happened_at(start - 7 * DAY + 30 * SECOND):
        move(agent, prior, Status.CLOSED)
    RequestClock.objects.create(
        request=ticking,
        first_response_due_at=start + 30 * SECOND,
        first_response_minutes=60,
    )
    client.force_login(agent)
    moments = ticking_picker(monkeypatch, start)
    url = reverse("desk:request-list") + "?view=resolved&q=Batch"
    before = client.get(url)
    listed = before.context["page_obj"]
    assert {ticket.pk for ticket in listed} == {ticket.pk for ticket in selected}
    totals = picker(before)
    assert (totals["recently-closed"], totals["resolved"], totals["overdue"]) == (1, 3, 0)
    post = client.post(
        url, {"action": "close", "requests": [f"{t.pk}:{t.revision}" for t in listed]}
    )
    assert post.status_code == 302
    # Start the new request after both boundaries passed, without another ticket write.
    moments[:] = [start + 60 * SECOND]
    result = client.get(post.url)
    assert result.status_code == 200
    assert "2 tickets changed." in result.content.decode()
    assert result.context["page_obj"].paginator.count == 0
    totals = picker(result)
    assert (totals["recently-closed"], totals["resolved"], totals["overdue"]) == (2, 1, 1)
    for ticket in selected:
        ticket.refresh_from_db()
        assert ticket.status == Status.CLOSED


def test_refused_bulk_change_redraws_counts_and_rows_at_one_time(
    client, agent, category, monkeypatch
):
    start = timezone.now()
    tickets = [new_request(agent, category) for _ in range(2)]
    for ticket in tickets:
        RequestClock.objects.create(
            request=ticket,
            first_response_due_at=start + 2 * SECOND,
            first_response_minutes=60,
        )
    client.force_login(agent)
    moments = ticking_picker(monkeypatch, start)
    response = client.post(
        reverse("desk:request-list") + "?view=overdue",
        {"action": "close", "requests": [f"{t.pk}:{t.revision}" for t in tickets]},
    )
    assert response.status_code == 200 and response.context["bulk_form"].errors
    assert moments[-1] > start + 2 * SECOND
    assert picker(response)["overdue"] == response.context["page_obj"].paginator.count == 0
    for ticket in tickets:
        ticket.refresh_from_db()
        assert ticket.status == Status.OPEN
