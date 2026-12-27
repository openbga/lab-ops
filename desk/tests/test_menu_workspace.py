"""The Workspace menu draws its ticket shortcuts for the account that opened it."""

from datetime import timedelta
from html import escape

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import AccessCapacity, AccessKind, AccessRecord
from desk import views
from region_access.models import RegionGrant, RegionPolicy
from teams import services as teams
from teams.models import ensure_default_team

from .test_contract import new_request
from .test_preferences_in_session import committed
from .test_saved_views import make_view

pytestmark = pytest.mark.django_db


def workspace(client, user):
    return client.get(reverse("desk:menu-workspace"), headers={"X-VR-User": str(user.pk)})


def test_menu_marks_only_the_resolved_system_queue(client, agent, settings):
    client.force_login(agent)
    saved = make_view(agent, "Private filter", {"view": "overdue"})
    url = reverse("desk:request-list")
    current = 'data-vr-tab="Overdue" aria-current="page"'
    assert current in client.get(url, {"view": "overdue"}).text
    page = client.get(url, {"view": "overdue", "saved": saved.pk})
    assert page.context["page_title"] == saved.name
    assert current not in page.text
    assert 'data-vr-tab="Private filter"' not in page.text

    # Error rendering must still offer the menu if Django rejected the query.
    settings.DATA_UPLOAD_MAX_NUMBER_FIELDS = 1
    error = client.get(url, {"view": "overdue", "saved": saved.pk})
    assert error.status_code == 400
    assert 'data-vr-tab="Overdue"' in error.text
    assert current not in error.text


def test_fragment_requires_the_same_signed_in_staff_reader(client, agent, clinic_portal, make_user):
    url = reverse("desk:menu-workspace")
    assert workspace(client, agent).status_code == 302
    for user in (clinic_portal, make_user("no_role")):
        client.force_login(user)
        assert workspace(client, user).status_code == 403
    client.force_login(agent)
    assert client.post(url).status_code == 405
    assert client.get(url).status_code == 403
    assert workspace(client, make_user("other", "technical")).status_code == 403
    page = workspace(client, agent)
    assert page.status_code == 200
    assert "no-store" in page["Cache-Control"] and "private" in page["Cache-Control"]
    assert "data-vr-workspace" in page.text
    assert "vr-workspace-saved" not in page.text
    assert "vr-workspace-recent" not in page.text


def test_common_queues_and_first_five_visible_saved_views_use_the_readers_counts(
    client, agent, category, privacy_category, make_user, join
):
    lead = make_user("lead", "supervisor")
    join(agent, ensure_default_team())
    new_request(agent, category, assignee=agent)
    new_request(lead, privacy_category)
    make_view(lead, "A shared view", {"view": "all"}, shared_with="everyone")
    make_view(lead, "Private supervisor view")
    for i in range(5):
        make_view(agent, f"My view {i}", {"view": "all"})
    client.force_login(agent)
    page = workspace(client, agent)
    assert [(item["key"], item["count"]) for item in page.context["queues"]] == [
        ("my-open", 1),
        ("unassigned", 0),
        ("my-teams", 1),
        ("overdue", 0),
        ("all", 1),
    ]
    assert [item["label"] for item in page.context["saved_views"]] == [
        "A shared view",
        "My view 0",
        "My view 1",
        "My view 2",
        "My view 3",
    ]
    assert "Private supervisor view" not in page.text and "My view 4" not in page.text
    assert page.text.count('class="vr-navlink-count"') == 10
    for item in page.context["queues"] + page.context["saved_views"]:
        assert f'href="{escape(item["url"])}"' in page.text
    assert all(item["count"] == 1 for item in page.context["saved_views"])


def test_more_saved_views_and_ticket_reads_do_not_add_queries(
    client, agent, category, django_assert_max_num_queries
):
    def add_item(index):
        ticket = new_request(agent, category)
        AccessRecord.objects.create(
            account=agent,
            capacity=AccessCapacity.LABORATORY,
            kind=AccessKind.TICKET,
            ticket_id=ticket.pk,
        )
        make_view(agent, f"View {index:02d}", {"view": "all"})
        return ticket.number

    client.force_login(agent)
    first = add_item(1)
    with CaptureQueriesContext(connection) as small:
        page = workspace(client, agent)
    assert [item["number"] for item in page.context["recent"]] == [first]
    assert [item["count"] for item in page.context["saved_views"]] == [1]

    # More than a page of tickets, their opens and saved views must still cost one
    # set of queries. Each visible count includes all tickets the reader can see.
    more = [add_item(i) for i in range(2, 27)]
    with django_assert_max_num_queries(len(small)):
        page = workspace(client, agent)
    assert [item["number"] for item in page.context["recent"]] == more[-3:][::-1]
    assert [item["count"] for item in page.context["saved_views"]] == [26] * 5


def test_three_distinct_numbers_from_own_ordinary_browser_reads_only(
    client, agent, category, make_user
):
    other = make_user("other", "technical")
    oldest, first, second, third, skipped = [new_request(agent, category) for _ in range(5)]
    now = timezone.now()

    def record(ticket, **changes):
        fields = {
            "account": agent,
            "capacity": AccessCapacity.LABORATORY,
            "kind": AccessKind.TICKET,
            "occurred_at": now,
            "ticket_id": ticket.pk,
        }
        AccessRecord.objects.create(**{**fields, **changes})

    # A repeated open counts once, with the access id breaking ties in the database clock.
    for ticket in (first, third, second, first, first):
        record(ticket)
    record(oldest, occurred_at=now - timedelta(days=1))
    record(skipped, account=other)
    record(skipped, capacity=AccessCapacity.CLIENT)
    record(skipped, assistant_connection_id=7)
    record(skipped, emergency_use_id=8)
    record(skipped, kind=AccessKind.HISTORY)
    client.force_login(agent)
    before = AccessRecord.objects.count()
    page = workspace(client, agent)
    assert AccessRecord.objects.count() == before
    assert [item["number"] for item in page.context["recent"]] == [
        first.number,
        second.number,
        third.number,
    ]
    for ticket in (first, second, third):
        url = reverse("desk:request-detail", args=[ticket.pk])
        assert f'href="{url}"><span>{ticket.number}</span>' in page.text
    assert first.subject not in page.text
    assert skipped.number not in page.text and oldest.number not in page.text


def test_recent_tickets_are_scoped_before_taking_the_first_three(
    client, agent, category, regional_network
):
    network = regional_network
    visible = new_request(network.admin, category, country="CA")
    hidden = [new_request(network.admin, category, country="AU") for _ in range(3)]
    client.force_login(agent)
    for ticket in (visible, *hidden):
        assert client.get(reverse("desk:request-detail", args=[ticket.pk])).status_code == 200
    north = network.regions["NORTH"]
    RegionGrant.objects.create(user=agent, granted_by=network.admin, region=north)
    RegionPolicy.objects.create(is_enabled=True)
    page = workspace(client, agent)
    assert [item["number"] for item in page.context["recent"]] == [visible.number]


@pytest.mark.django_db(transaction=True)
def test_membership_loss_applies_to_both_saved_views_and_recents_on_the_next_reading(
    client, agent, make_user, privacy_category, quality, join, monkeypatch
):
    lead = make_user("lead", "supervisor")
    membership = join(agent, quality)
    ticket = new_request(lead, privacy_category)
    make_view(lead, "Team view", {"view": "all"}, shared_with="team", team=quality)
    client.force_login(agent)
    assert client.get(reverse("desk:request-detail", args=[ticket.pk])).status_code == 200
    picker = views._view_picker

    def remove_after_count(*args, **kwargs):
        result = picker(*args, **kwargs)
        committed(lambda: teams.remove_member(actor=lead, membership=membership))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(views, "_view_picker", remove_after_count)
        current = workspace(client, agent)
    assert "Team view" in current.text and ticket.number in current.text
    following = workspace(client, agent)
    assert "Team view" not in following.text and ticket.number not in following.text
