"""Check ownership, dates, state and navigation for both kinds of action on Due."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from nonconformance import capa_services, services
from nonconformance.models import CapaAction, CorrectiveAction

pytestmark = pytest.mark.django_db


@pytest.fixture(params=["corrective-actions", "capa-actions"])
def action_list(request, module_on, lead):
    key = request.param
    if key == "corrective-actions":
        parent = services.raise_nonconformance(
            actor=lead,
            title="Dock inspection",
            description="Inspect the dock.",
            source="equipment",
            severity="major",
        )

        def make(person, label, day, state):
            finished = state != "open"
            return CorrectiveAction.objects.create(
                nonconformance=parent,
                assignee=person,
                description=label,
                due_on=day,
                status=state,
                created_by=lead,
                finished_at=timezone.now() if finished else None,
                finished_by=lead if finished else None,
                finish_note="Work ended." if finished else "",
            )

        return key, make, "status", ["done", "cancelled"]

    parent = capa_services.raise_capa(
        actor=lead,
        title="Dock inspections",
        problem="Missing inspections.",
        origin="trend",
        owner=lead,
    )

    def make(person, label, day, state):
        finished = state in {"done", "verified"}
        removed = state == "removed"
        verified = state == "verified"
        return CapaAction.objects.create(
            capa=parent,
            owner=person,
            description=label,
            kind="corrective",
            done_when="Inspection recorded.",
            due_on=day,
            state=state,
            approved_in=1 if state in {"open", "done", "verified"} else None,
            created_by=lead,
            finished_at=timezone.now() if finished else None,
            finished_by=person if finished else None,
            finish_note="Inspection recorded." if finished else "",
            removed_at=timezone.now() if removed else None,
            removed_by=lead if removed else None,
            removed_after=0 if removed else None,
            removal_reason="Duplicate." if removed else "",
            verified_at=timezone.now() if verified else None,
            verified_by=lead if verified else None,
        )

    return key, make, "state", ["done", "verified", "removed"]


def action_url(key):
    return reverse(
        "nonconformance:action-list"
        if key == "corrective-actions"
        else "nonconformance:capa-action-list"
    )


def load_row(client):
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    return next(item for item in response.context["queues"] if item.row.key == "due")


def listed(client, url, **params):
    response = client.get(url, params) if params else client.get(url)
    assert response.status_code == 200
    return response.context["page_obj"]


def test_action_states_and_linked_mine_list(client, action_list, agent, tech):
    key, make, state_field, finished_states = action_list
    today = timezone.localdate()
    early = today - timedelta(days=4)
    past = make(agent, "Earlier", early, "open")
    due = make(agent, "Today", today, "open")
    later = make(agent, "Later", today + timedelta(days=3), "open")
    other = make(tech, "Other owner", early, "open")
    finished = [
        make(agent, "Finished " + state, early - timedelta(days=4), state)
        for state in finished_states
    ]
    expected = [past, due, later]
    if key == "capa-actions":
        expected.insert(0, make(agent, "Plan", early - timedelta(days=1), "planned"))

    client.force_login(agent)
    row = load_row(client)
    assert (row.count, row.oldest_at) == (len(expected), expected[0].due_on)
    assert [(part["key"], part["count"]) for part in row.parts] == [("overdue", 1)]
    assert {item["identity"] for item in listed(client, row.url)} == {
        str(obj.pk) for obj in expected
    }
    assert [item["identity"] for item in listed(client, row.parts[0]["url"])] == [str(past.pk)]

    url = action_url(key)
    assert list(listed(client, url, show="mine")) == expected
    assert list(listed(client, url, show="overdue")) == [past, other]
    assert list(listed(client, url, show="any", q="FINISHED", **{state_field: "done"})) == [
        finished[0]
    ]
    sorted_mine = listed(client, url, show="mine", sort="-due_on", per_page=50)
    assert list(sorted_mine) == expected[::-1]
    assert sorted_mine.paginator.per_page == 50
    invalid = client.get(url, {"show": "unknown"})
    assert invalid.context["filter_form"].has_error("show")
    assert invalid.context["page_obj"].paginator.count == 0


def test_overdue_actions_use_the_laboratory_day_on_both_pages(
    client, action_list, agent, settings, monkeypatch
):
    key, make, _, _ = action_list
    settings.TIME_ZONE = "America/New_York"
    day = date(2026, 12, 10)
    make(agent, "Dock inspection", day, "open")
    # In New York it is 23:59 on the due date. The active Tokyo calendar already says tomorrow.
    moment = datetime(2026, 12, 11, 4, 59, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: moment)
    with timezone.override("Asia/Tokyo"):
        client.force_login(agent)
        counts = []
        labels = []
        for minutes in (0, 2):
            moment += timedelta(minutes=minutes)
            row = load_row(client)
            [work] = listed(client, row.url)
            assert work["late"] == bool(minutes)
            linked = client.get(action_url(key), {"show": "mine"})
            assert linked.status_code == 200
            assert len(linked.context["page_obj"]) == 1
            body = linked.content.decode().split("<tbody>")[1].split("</tbody>")[0]
            labels.extend(label for label in ("Due today", "Overdue 1 d") if label in body)
            overdue = listed(client, action_url(key), show="overdue")
            counts.append((row.parts[0]["count"], overdue.paginator.count))
    assert (counts, labels) == ([(0, 0), (1, 1)], ["Due today", "Overdue 1 d"])
