"""Every Show view uses the laboratory day on which that GET read its work."""

import re
from datetime import UTC, date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from nonconformance import capa_views, views
from nonconformance.models import CapaActionExtension
from nonconformance.tests.test_review_my_work_round1_actions import action_list as action_list

DAY = date(2026, 12, 10)
BEFORE = datetime(2026, 12, 11, 4, 59, 59, tzinfo=UTC)
AFTER = BEFORE + timedelta(seconds=2)
BADGE = re.compile(r"Overdue \d+ d|Due today|Due in \d+ d")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("action_list", "show"),
    [
        (name, show)
        for name, choices in (
            ("corrective-actions", ("", "mine", "overdue", "any")),
            ("capa-actions", ("", "mine", "overdue", "verify", "extension", "any")),
        )
        for show in choices
    ],
    indirect=["action_list"],
)
def test_show_membership_and_rendered_due_pills_before_and_after_midnight(
    client, action_list, show, agent, tech, settings, monkeypatch
):
    key, make, _, finished_states = action_list
    past = make(tech, "Review labels", DAY - timedelta(days=1), "open")
    due = make(agent, "Inspect dock", DAY, "open")
    tomorrow = make(agent, "Check supplies", DAY + timedelta(days=1), "open")
    distant = make(agent, "Order stock", DAY + timedelta(days=31), "open")
    finished = [make(agent, "Filed as " + state, DAY, state) for state in finished_states]
    opened = [past, due, tomorrow, distant]
    mine = [due, tomorrow, distant]
    all_actions = opened + finished
    if key == "capa-actions":
        planned = make(agent, "Assign work", DAY, "planned")
        mine.append(planned)
        all_actions.append(planned)
        CapaActionExtension.objects.create(
            action=due,
            due_on_before=DAY,
            new_due_on=DAY + timedelta(days=5),
            asked_by=agent,
            reason="Allow another inspection.",
        )

    module = views if key == "corrective-actions" else capa_views
    grid_response = module.list_response
    moment = BEFORE
    settings.TIME_ZONE = "America/New_York"
    monkeypatch.setattr(timezone, "now", lambda: moment)

    def build_grid(*args, **kwargs):
        nonlocal moment
        moment = AFTER
        return grid_response(*args, **kwargs)

    monkeypatch.setattr(module, "list_response", build_grid)
    route = "action-list" if key == "corrective-actions" else "capa-action-list"
    with timezone.override("Asia/Tokyo"):
        client.force_login(agent)
        for day_index in (0, 1):
            response = client.get(reverse(f"nonconformance:{route}"), {"show": show})
            assert response.status_code == 200
            assert not response.context["filter_form"].errors
            expected = {
                "": opened,
                "mine": mine,
                "overdue": [past] if day_index == 0 else [past, due],
                "verify": [finished[0]],
                "extension": [due],
                "any": all_actions,
            }[show]
            displayed = list(response.context["page_obj"])
            assert {record.pk for record in displayed} == {record.pk for record in expected}

            pills = {
                past.pk: ("Overdue 1 d", "Overdue 2 d"),
                due.pk: ("Due today", "Overdue 1 d"),
                tomorrow.pk: ("Due in 1 d", "Due today"),
                distant.pk: ("", "Due in 30 d"),
            }
            table = response.content.decode().split("<tbody>")[1].split("</tbody>")[0]
            rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, flags=re.S)
            for record, html in zip(displayed, rows, strict=True):
                row_text = strip_tags(html)
                assert record.description in row_text
                badge = pills.get(record.pk, ("", ""))[day_index]
                assert BADGE.findall(row_text) == ([badge] if badge else [])
                if key == "capa-actions":
                    assert ("More time asked" in row_text) == (record.pk == due.pk)
