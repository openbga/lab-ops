"""Counts on the ticket list belong to the viewer, at the same instant as the rows."""

from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from desk import services, views
from desk.lists import SYSTEM_VIEWS
from desk.models import SavedView
from desk.story import happened_at
from region_access.models import RegionGrant, RegionPolicy
from service_levels.models import RequestClock
from teams import services as teams
from teams.models import ensure_default_team

from .test_contract import new_request
from .test_preferences_in_session import committed
from .test_saved_views import make_view

pytestmark = pytest.mark.django_db


def test_many_queues_keep_one_count_query_and_constant_page_queries(
    client, agent, category, join, clinic, clinic_site, regional_network
):
    team = ensure_default_team()
    join(agent, team, lead=True)
    clinic.account_owner = agent
    clinic.save(update_fields=["account_owner"])
    ticket = new_request(
        agent, category, client=clinic, site=clinic_site, subject="Match 0!", country="CA"
    )
    services.take(actor=agent, request=ticket, expected_revision=ticket.revision)
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(agent)
    url = reverse("desk:request-list")

    def queries():
        with CaptureQueriesContext(connection) as captured:
            response = client.get(url)
        assert response.status_code == 200
        counts = [
            q["sql"] for q in captured if "desk_servicerequest" in q["sql"] and "COUNT(" in q["sql"]
        ]
        assert len(counts) == 2  # one for every queue together, one for the paginator
        assert sum("FILTER (WHERE" in sql for sql in counts) == 1
        return len(captured), response.context["saved_views"]

    filters = {
        "team": str(team.pk),
        "region": str(ticket.region_id),
        "laboratory": str(ticket.laboratory_id),
        "group_by": "region",
        "age_min": "0",
        "person": str(agent.pk),
        "category": str(category.pk),
        "client": str(clinic.pk),
        "site": str(clinic_site.pk),
        "assignee": "me",
        "oversight": "yes",
        "owner_person": str(agent.pk),
        "unrestricted": "yes",
    }
    make_view(agent, "One", filters)
    make_view(agent, "Reviews", {"complaint": "review"})
    client.get(url)  # The first staff page also records the initial What's new marker.
    baseline, few = queries()
    assert [item["count"] for item in few] == [1, 0]
    size = 3 * len(SYSTEM_VIEWS)
    SavedView.objects.bulk_create(
        [
            SavedView(
                name=f"Queue {i}",
                owner=agent,
                filters={**filters, "q": f"Match {i}!", "complaint": "review" if i % 2 else ""},
            )
            for i in range(size)
        ]
    )
    total, many = queries()
    assert len(many) == size + len(few)
    assert {item["label"] for item in many if item["count"]} == {"Queue 0", "One"}
    assert total == baseline


def test_visible_queues_count_the_rows_at_their_links(
    client, make_user, agent, category, privacy_category, quality, join, clinic_portal
):
    lead = make_user("lead", "supervisor")
    team = ensure_default_team()
    join(agent, team)
    mine = new_request(agent, category, assignee=agent)
    new_request(lead, privacy_category)
    new_request(lead, category)
    make_view(agent, "My list", {"view": "all"})
    make_view(lead, "Team", {"assignee": "me"}, shared_with="team", team=team)
    make_view(lead, "Everyone", {"status": "open"}, shared_with="everyone")
    make_view(lead, "Private")
    make_view(lead, "Other", shared_with="team", team=quality)
    url = reverse("desk:request-list")
    client.force_login(clinic_portal)
    assert client.get(url).status_code == 403
    client.force_login(agent)
    page = client.get(url, {"view": "all", "q": "extra search"})
    assert not page.context["page_obj"].paginator.count
    saved = page.context["saved_views"]
    assert {item["label"]: item["count"] for item in saved} == {
        "My list": 2,
        "Everyone": 2,
        "Team": 1,
    }
    for item in saved:
        opened = client.get(item["url"])
        assert opened.context["page_obj"].paginator.count == item["count"]
        current = [v["url"] for v in opened.context["context_items"] if v["current"]]
        assert current == [item["url"]]
        if item["label"] == "Team":
            assert [row.pk for row in opened.context["page_obj"]] == [mine.pk]


def test_stale_saved_choices_and_invalid_filters_match_no_tickets(
    client, agent, make_user, category
):
    former = make_user("former", "technical")
    new_request(agent, category)
    make_view(agent, "Former", {"person": str(former.pk)})
    former.is_active = False
    former.save(update_fields=["is_active"])
    for index, bad in enumerate(
        ({"status": "obsolete"}, {"client": "missing"}, {"team": "9" * 20}, ["invalid"])
    ):
        SavedView.objects.create(owner=agent, name=f"Old {index}", filters=bad)
    client.force_login(agent)
    page = client.get(reverse("desk:request-list"))
    assert len(page.context["saved_views"]) == 5
    for item in page.context["saved_views"]:
        opened = client.get(item["url"])
        assert opened.context["filter_form"].errors
        assert item["count"] == opened.context["page_obj"].paginator.count == 0


def test_saved_clock_counts_share_the_lists_moment(client, agent, category, monkeypatch):
    start = timezone.now()
    now = start
    ticket = new_request(agent, category)
    RequestClock.objects.create(
        request=ticket,
        first_response_due_at=start + timedelta(seconds=1),
        first_response_minutes=60,
    )
    make_view(agent, "Soon", {"clock": "due_soon"})
    make_view(agent, "Late", {"clock": "overdue"})
    client.force_login(agent)
    url = next(
        item["url"]
        for item in client.get(reverse("desk:request-list")).context["saved_views"]
        if item["label"] == "Soon"
    )
    count = views.queue_counts

    def advance(*args):
        nonlocal now
        result = count(*args)
        now = start + timedelta(seconds=2)
        return result

    monkeypatch.setattr(views, "queue_counts", advance)
    monkeypatch.setattr(timezone, "now", lambda: now)
    for expected in ([1, 0], [0, 1]):
        counted_at = now
        with timezone.override("Pacific/Honolulu"):
            page = client.get(url)
        assert page.context["counted_at"] == counted_at
        stamp = timezone.localtime(counted_at).strftime("%H:%M")
        assert f">{stamp}</time>" in page.text and "Counted at" in page.text
        assert [v["count"] for v in page.context["saved_views"]] == expected
        assert page.context["page_obj"].paginator.count == expected[0]


@pytest.mark.django_db(transaction=True)
def test_membership_change_between_counts_and_rows_applies_on_the_next_reading(
    client, make_user, agent, privacy_category, quality, join, monkeypatch
):
    lead = make_user("lead", "supervisor")
    membership = join(agent, quality)
    restricted = new_request(lead, privacy_category)
    make_view(lead, "Team only", {"view": "all"}, shared_with="team", team=quality)
    client.force_login(agent)
    path = reverse("desk:request-list")
    url = client.get(path).context["saved_views"][0]["url"]
    picker = views._view_picker

    def remove_after_count(*args):
        result = picker(*args)
        committed(lambda: teams.remove_member(actor=lead, membership=membership))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(views, "_view_picker", remove_after_count)
        page = client.get(url)
    assert page.context["saved_views"][0]["count"] == 1
    assert [row.pk for row in page.context["page_obj"]] == [restricted.pk]
    next_page = client.get(url)
    assert not next_page.context["saved_views"]
    assert b"Team only" not in next_page.content
    (current,) = [item for item in next_page.context["context_items"] if item["current"]]
    assert current["label"] == "All tickets"
    assert current["count"] == next_page.context["page_obj"].paginator.count == 0


def test_shared_location_queues_and_split_pane_use_the_readers_scope(
    client, agent, category, regional_network, water, water_site
):
    network = regional_network
    north = network.regions["NORTH"]
    visible = new_request(network.admin, category, country="CA")
    hidden = new_request(network.admin, category, country="AU", client=water, site=water_site)
    for name, params in (
        ("Regional", {"region": str(north.pk)}),
        ("Laboratory", {"laboratory": str(visible.laboratory_id)}),
        ("Other site", {"site": str(water_site.pk), "client": str(water.pk)}),
    ):
        make_view(
            network.admin,
            name,
            {"view": "all", "group_by": "region", **params},
            sort="clock",
            shared_with="everyone",
        )
    RegionGrant.objects.create(user=agent, granted_by=network.admin, region=north)
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(agent)
    page = client.get(reverse("desk:request-list"), {"view": "all", "ticket": hidden.pk})
    assert list(page.context["page_obj"]) == [visible]
    assert {v["label"]: v["count"] for v in page.context["saved_views"]} == {
        "Regional": 1,
        "Laboratory": 1,
        "Other site": 0,
    }
    for item in page.context["saved_views"]:
        opened = client.get(item["url"])
        assert opened.context["page_obj"].paginator.count == item["count"]
        assert opened.context["sort"] == "clock"
        assert hidden.number not in opened.text and water.name not in opened.text
    pane = client.get(
        reverse("desk:request-detail", args=[hidden.pk]),
        {"list": page.context["list_query"]},
        headers={"X-VR-Ticket-Pane": "1"},
    )
    assert pane.status_code == 404 and hidden.number not in pane.text


def test_saved_queues_use_organization_dates_and_each_laboratorys_age(
    client, agent, category, regional_network, join, settings
):
    settings.TIME_ZONE = "UTC"
    network = regional_network
    join(agent, network.teams["NORTH"])
    with happened_at(datetime(2026, 1, 2, 2, tzinfo=UTC)):
        # January 1 at the reader's laboratory, January 2 at the organization and in Sydney.
        category.default_team = network.teams["NORTH"]
        category.save(update_fields=["default_team"])
        north = new_request(network.admin, category, country="CA")
        category.default_team = network.teams["SOUTH"]
        category.save(update_fields=["default_team"])
        south = new_request(network.admin, category, country="AU")
    RegionGrant.objects.create(
        user=agent, granted_by=network.admin, region=network.regions["SOUTH"]
    )
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(agent)
    with happened_at(datetime(2026, 1, 9, 6, tzinfo=UTC)):
        dates = {"view": "all", "created_from": "2026-01-02", "created_to": "2026-01-02"}
        make_view(agent, "Older", {**dates, "age_min": "8"})
        make_view(agent, "Younger", {**dates, "age_max": "7"})
        page = client.get(reverse("desk:request-list"))
        assert "01:00 EST" in page.text and "Date filters use UTC" in page.text
        expected = {"Older": north, "Younger": south}
        for item in page.context["saved_views"]:
            assert item["count"] == 1
            opened = client.get(item["url"])
            assert list(opened.context["page_obj"]) == [expected[item["label"]]]
