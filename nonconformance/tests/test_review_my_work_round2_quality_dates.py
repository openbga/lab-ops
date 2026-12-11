"""Quality lists and the laboratory day, including a single Overdue request spanning midnight."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from nonconformance import capa_views, views
from nonconformance.tests.test_review_my_work_round1_actions import action_list as action_list

pytestmark = pytest.mark.django_db
DAY = date(2026, 12, 10)
BEFORE = datetime(2026, 12, 11, 4, 59, 59, tzinfo=UTC)
AFTER = BEFORE + timedelta(seconds=2)


def action_page(client, url, **params):
    response = client.get(url, params)
    assert response.status_code == 200
    return response


def table_body(response):
    return response.content.decode().split("<tbody>")[1].split("</tbody>")[0]


def test_pills_filters_and_nc_marks_use_lab_midnight_while_active_zone_is_behind(
    client, action_list, agent, settings, monkeypatch
):
    key, make, _, _ = action_list
    settings.TIME_ZONE = "America/New_York"
    action = make(agent, "Check the dock", DAY, "open")
    make(agent, "Finished earlier", DAY - timedelta(days=1), "done")
    kind = "action-list" if key == "corrective-actions" else "capa-action-list"
    url = reverse(f"nonconformance:{kind}")
    moment = BEFORE
    monkeypatch.setattr(timezone, "now", lambda: moment)
    with timezone.override("Pacific/Honolulu"):
        client.force_login(agent)
        for instant, due, overdue in [(BEFORE, "Due today", False), (AFTER, "Overdue 1 d", True)]:
            moment = instant
            mine = action_page(client, url, show="mine")
            assert list(mine.context["page_obj"]) == [action]
            assert due in table_body(mine)
            overdue_list = action_page(client, url, show="overdue")
            assert list(overdue_list.context["page_obj"]) == ([action] if overdue else [])
            if key == "corrective-actions":
                register = action_page(client, reverse("nonconformance:list"))
                (record,) = register.context["page_obj"]
                assert record.has_overdue_actions == overdue
                expected_mark = "Overdue action" if overdue else "Open actions"
                assert expected_mark in table_body(register)


def test_overdue_filter_and_its_due_pill_agree_when_midnight_falls_during_one_get(
    client, action_list, agent, settings, monkeypatch
):
    key, make, _, _ = action_list
    settings.TIME_ZONE = "America/New_York"
    make(agent, "Inspect the dock", DAY, "open")
    earlier = make(agent, "Inspect the store", DAY - timedelta(days=1), "open")
    moment = BEFORE
    monkeypatch.setattr(timezone, "now", lambda: moment)

    module = views if key == "corrective-actions" else capa_views
    grid = module.list_response

    def render_after_midnight(*args, **kwargs):
        nonlocal moment
        moment = AFTER
        return grid(*args, **kwargs)

    monkeypatch.setattr(module, "list_response", render_after_midnight)
    kind = "action-list" if key == "corrective-actions" else "capa-action-list"
    with timezone.override("Pacific/Honolulu"):
        client.force_login(agent)
        response = action_page(client, reverse(f"nonconformance:{kind}"), show="overdue")
    assert earlier in list(response.context["page_obj"])
    # Either calendar day is coherent. Every displayed row of Overdue must say it is overdue.
    assert "Due today" not in table_body(response), "The Overdue list includes a Due today row."
