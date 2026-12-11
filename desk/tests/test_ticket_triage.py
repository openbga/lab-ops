"""Triage groups use the state at list time, including in the ticket's neighbours."""

import re
from datetime import timedelta

import pytest
from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone

from core.models import UserPreference
from desk.lists import ordered_requests
from service_levels.models import RequestClock

from .test_contract import new_request

pytestmark = pytest.mark.django_db


def test_clock_groups_before_paging_and_matches_neighbours(client, agent, category):
    now = timezone.now()

    def clock(minutes, target=60, **state):
        ticket = new_request(agent, category)
        RequestClock.objects.create(
            request=ticket,
            resolution_due_at=now + timedelta(minutes=minutes),
            resolution_minutes=target,
            **state,
        )
        return ticket.pk

    none = new_request(agent, category).pk
    missed = clock(-240, resolution_met_at=now, resolution_missed=True)
    met = clock(120, resolution_met_at=now)
    paused = clock(-120, paused_since=now)
    # The earlier deadline is on track while a later one is due soon.
    track = clock(90)
    soon = clock(120, target=900)
    overdue = [clock(-n) for n in range(26, 0, -1)]
    client.force_login(agent)
    url = reverse("desk:request-list")

    for sort, first in (("clock", overdue), ("-clock", overdue[::-1])):
        expected = first + [soon, track, paused, met, missed, none]
        params = QueryDict(f"view=all&sort={sort}")
        neighbours = ordered_requests(agent, params).values_list("pk", flat=True)
        assert list(neighbours) == expected
        for page, labels in [
            (1, ["Overdue"]),
            (2, ["Overdue", "Due soon", "On track", "Paused", "Met", "Missed", "No target"]),
        ]:
            response = client.get(url, {"view": "all", "page": page, "sort": sort})
            assert [row.pk for row in response.context["page_obj"]] == expected[
                (page - 1) * 25 : page * 25
            ]
            assert (
                re.findall(
                    r'<span class="vr-ticket-group">([^<]+)</span>', response.content.decode()
                )
                == labels
            )
    page = client.get(url, {"view": "all", "sort": "number"})
    assert b"vr-ticket-group" not in page.content


def test_shortcuts_are_an_opt_in_boolean_for_one_account(client, agent, make_user):
    client.force_login(agent)
    key = "desk.shortcuts"

    def set_shortcuts(value):
        return client.post(
            "/preferences/", {"key": key, "value": value}, content_type="application/json"
        ).status_code

    assert set_shortcuts("true") == 400
    assert not UserPreference.objects.filter(user=agent, key=key).exists()
    assert set_shortcuts(True) == 204
    assert UserPreference.objects.get(user=agent, key=key).value is True
    client.force_login(make_user("other", "client_services"))
    page = client.get(reverse("desk:request-list"))
    assert b'"desk.shortcuts": true' not in page.content
    client.force_login(agent)
    assert set_shortcuts(False) == 204
    assert UserPreference.objects.get(user=agent, key=key).value is False


def test_each_location_starts_its_own_clock_groups(client, agent, category, regional_network):
    tickets = []
    for code, country in (("SOUTH", "AU"), ("NORTH", "CA"), ("NORTH", "CA")):
        category.default_team = regional_network.teams[code]
        category.save(update_fields=["default_team"])
        ticket = new_request(agent, category, country=country)
        tickets.append(ticket)
    client.force_login(agent)
    for group in ("region", "laboratory"):
        params = QueryDict(f"view=all&group_by={group}&sort=-clock")
        page = client.get(reverse("desk:request-list"), params)
        assert (
            list(page.context["page_obj"])
            == list(ordered_requests(agent, params))
            == [tickets[1], tickets[2], tickets[0]]
        )
        assert page.text.count('<span class="vr-ticket-group">No target</span>') == 2
