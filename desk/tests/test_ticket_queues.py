"""Counts on the ticket list belong to the viewer, at the same instant as the rows."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from desk import views
from desk.lists import SYSTEM_VIEWS
from desk.models import SavedView
from service_levels.models import RequestClock
from teams import services as teams
from teams.models import ensure_default_team

from .test_contract import new_request
from .test_preferences_in_session import committed
from .test_saved_views import make_view

pytestmark = pytest.mark.django_db


def test_many_queues_keep_one_count_query_and_constant_page_queries(
    client, agent, category, join, clinic, clinic_site
):
    team = ensure_default_team()
    join(agent, team, lead=True)
    clinic.account_owner = agent
    clinic.save(update_fields=["account_owner"])
    new_request(
        agent, category, client=clinic, site=clinic_site, assignee=agent, subject="Match 0!"
    )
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
