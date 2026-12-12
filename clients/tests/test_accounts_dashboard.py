"""Account owners, the actions in their dashboard and their underlying list filters."""

from datetime import timedelta
from itertools import count
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts import grant_ends
from clients.models import Client, PortalAccess
from desk.date_filters import laboratory_day_start
from desk.models import EntryKind, RequestEntry, ServiceRequest, Status
from service_levels.models import RequestClock, ServiceTarget
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner(make_user, clinic):
    user = make_user("owner", "technical")
    clinic.account_owner = user
    clinic.save()
    return user


@pytest.fixture
def ticket(owner):
    team = Team.objects.create(name="Examples", slug="examples")
    regular = RequestCategory.objects.create(name="General", key="general")
    private = RequestCategory.objects.create(name="Private", key="private", is_restricted=True)
    numbers = count(1)

    def create(org, restricted=False, **kwargs):
        return ServiceRequest.objects.create(
            number=f"REQ-{next(numbers):06}",
            client=org,
            category=private if restricted else regular,
            channel="email",
            team=team,
            created_by=owner,
            subject="Synthetic subject",
            **kwargs,
        )

    return create


def board(client, **params):
    return client.get(reverse("dashboard"), {"dashboard": "client-accounts", **params})


def row(response, key):
    return next(r for r in response.context["queues"] if r.row.key == key)


def listed(client, url, **params):
    page = client.get(url, params) if params else client.get(url)
    assert page.status_code == 200
    return {obj.pk for obj in page.context["page_obj"]}


def test_access_tracks_active_ownership_and_empty_manager(client, owner, clinic, make_user):
    client.force_login(owner)
    assert board(client).status_code == 200
    clinic.is_active = False
    clinic.save()
    assert board(client).status_code == 404
    client.force_login(make_user("manager", "account_manager"))
    empty = board(client)
    assert empty.status_code == 200 and "You own no active organizations" in empty.text
    assert "Edit organization" in empty.text and "Account owner" in empty.text
    client.force_login(make_user("portal", client=clinic))
    assert board(client).url == reverse("portal:home")
    assert client.get(reverse("clients:client-list"), {"account_owner": "me"}).status_code == 403


def test_filter_by_owner_on_both_lists(client, owner, make_user, clinic, water, ticket):
    colleague = make_user("other", "client_services")
    portal = make_user("external", client=clinic)
    water.account_owner = colleague
    water.save()
    mine = ticket(clinic)
    theirs = ticket(water)
    ticket(water, restricted=True)
    former = Client.objects.create(name="Former example", is_active=False, account_owner=owner)
    ticket(former)
    client.force_login(owner)
    for route, first, second in (
        ("clients:client-list", clinic, water),
        ("desk:request-list", mine, theirs),
    ):
        base = {"view": "all"} if route == "desk:request-list" else {"active": "yes"}
        assert listed(client, reverse(route), **base, account_owner="me") == {first.pk}
        assert listed(client, reverse(route), **base, owner_person=colleague.pk) == {second.pk}
        assert not listed(
            client, reverse(route), **base, owner_person=colleague.pk, account_owner="me"
        )
        invalid = client.get(reverse(route), {**base, "owner_person": portal.pk})
        assert (
            "owner_person" in invalid.context["filter_form"].errors
            and not invalid.context["page_obj"]
        )
    assert listed(client, reverse("clients:client-list"), account_owner="me", active="no") == {
        former.pk
    }


def test_access_by_last_day_counts_accounts_and_organizations(
    client, owner, clinic, water, make_user
):
    today = grant_ends.database_today()
    for i, (org, offset, active) in enumerate(
        [
            (clinic, 0, True),
            (clinic, 30, True),
            (clinic, 31, True),
            (clinic, 1, False),
            (clinic, -1, True),
            (clinic, None, True),
            (water, 4, True),
        ]
    ):
        user = make_user(f"private-account-{i}", client=org, is_active=active)
        end = grant_ends.end_of(today + timedelta(days=offset)) if offset is not None else None
        PortalAccess.objects.create(client=org, user=user, whole_organization=True, ends_at=end)
    # An end date grants no access by itself. The portal requires a site or organization scope.
    PortalAccess.objects.create(
        client=clinic,
        user=make_user("empty-grant", client=clinic),
        ends_at=grant_ends.end_of(today),
    )
    client.force_login(owner)
    response = board(client)
    access = row(response, "account-access")
    assert access.count == 1 and access.parts[0]["count"] == 2
    assert "private-account-" not in response.text
    assert listed(client, access.url) == {clinic.pk}
    assert not listed(client, reverse("clients:client-list"), portal_before=today.isoformat())
    assert listed(
        client,
        reverse("clients:client-list"),
        portal_before=(today + timedelta(days=5)).isoformat(),
    ) == {clinic.pk, water.pk}


@timezone.override("Pacific/Honolulu")
def test_work_and_service_links_scope_and_history(client, owner, clinic, water, ticket, make_user):
    user = make_user("external", client=clinic)
    first = laboratory_day_start(grant_ends.today() - timedelta(days=89))
    now = timezone.now()
    with patch("django.utils.timezone.now", return_value=first - timedelta(seconds=1)):
        old = ticket(clinic, status=Status.CLOSED, closed_at=now, resolved_at=now)
    target = ServiceTarget.objects.create(name="Example target", resolution_minutes=60)
    RequestClock.objects.create(
        request=old, target=target, resolution_due_at=now - timedelta(seconds=1)
    )
    with patch("django.utils.timezone.now", return_value=first):
        complaint = ticket(clinic, is_complaint=True)
        reply = RequestEntry.objects.create(
            request=complaint, kind=EntryKind.REPLY, author=user, body="Private example"
        )
    RequestClock.objects.create(request=complaint, target=target, resolution_due_at=first)
    RequestEntry.objects.create(
        request=complaint, kind=EntryKind.NOTE, author=owner, body="Internal example"
    )
    waiting = ticket(clinic, status=Status.WAITING_CLIENT)
    restricted = ticket(clinic, is_complaint=True, restricted=True)
    ticket(water)
    client.force_login(owner)
    response = board(client)
    assert "Synthetic subject" not in response.text and "Private example" not in response.text
    assert water.name not in response.text and restricted.number not in response.text
    opened = row(response, "account-tickets")
    assert opened.count == 2 and [p["count"] for p in opened.parts] == [1, 1]
    assert listed(client, opened.url) == {complaint.pk, waiting.pk}
    complaints = row(response, "account-complaints")
    assert complaints.count == 1 and complaints.parts[0]["count"] == 1
    for part in opened.parts + complaints.parts:
        assert listed(client, part["url"]) == {complaint.pk}
    data = response.context["details"]
    assert [t["pk"] for t in data["longest"]] == [complaint.pk]
    [org] = data["service"]
    assert org["last_contact"] == reply.created_at
    for figure, expected in zip(
        org["counts"],
        [{complaint.pk, waiting.pk}, {complaint.pk, waiting.pk}, {complaint.pk}, {old.pk}],
        strict=True,
    ):
        assert figure["count"] == len(expected)
        assert listed(client, figure["url"]) == expected
    # A supervisor may act on a restricted ticket, but complaint totals and the
    # 90-day service figures still exclude it.
    supervisor = make_user("super", "supervisor")
    clinic.account_owner = supervisor
    clinic.save()
    client.force_login(supervisor)
    response = board(client)
    assert row(response, "account-complaints").count == 1
    [org] = response.context["details"]["service"]
    assert [f["count"] for f in org["counts"]] == [3, 2, 1, 1]


def test_wait_order_and_latest_contact(client, owner, clinic, ticket):
    tickets = [ticket(clinic, status=Status.WAITING_THIRD_PARTY) for _ in range(7)]
    RequestEntry.objects.create(
        request=tickets[0], kind=EntryKind.REPLY, author=owner, body="Example reply"
    )
    contact = RequestEntry.objects.create(
        request=tickets[1],
        kind=EntryKind.CONTACT,
        author=owner,
        body="Example call",
        contact_direction="from_client",
        contact_channel="phone",
        contact_outcome="spoke_with",
    )
    RequestEntry.objects.create(
        request=tickets[1], kind=EntryKind.NOTE, author=owner, body="Internal example"
    )
    client.force_login(owner)
    data = board(client).context["details"]
    assert [t["pk"] for t in data["longest"]] == [t.pk for t in tickets[1:6]]
    assert data["service"][0]["last_contact"] == contact.created_at


def test_forty_organizations_have_fixed_cost_and_ten_rows_per_page(client, owner, clinic, ticket):
    client.force_login(owner)
    ticket(clinic)
    board(client)
    with CaptureQueriesContext(connection) as small:
        one = board(client)
    assert one.context["details"]["service"].paginator.count == 1
    for i in range(39):
        org = Client.objects.create(name=f"Other example {i:02}", account_owner=owner)
        ticket(org)
    ticket(org)
    with CaptureQueriesContext(connection) as large:
        many = board(client)
    page = many.context["details"]["service"]
    assert page[0]["pk"] == org.pk and len(page) == 10
    assert page.paginator.count == 40 and page.paginator.num_pages == 4
    assert len(small) == len(large)
    assert "dashboard=client-accounts&amp;page=2" in many.text
    page4 = board(client, page=4).context["details"]["service"]
    assert len(page4) == 10 and page4.number == 4


def test_regional_ownership_and_ticket_visibility_govern_every_breakdown(
    client, regional_network, owner, clinic, water, ticket
):
    from region_access.models import RegionGrant, RegionPolicy

    water.account_owner = owner
    water.save()
    region = regional_network.regions["NORTH"]
    away = regional_network.regions["SOUTH"]
    mine = ticket(clinic, region=region, is_complaint=True)
    hidden = ticket(clinic, region=away, is_complaint=True)
    other = ticket(water, region=away)
    grant = RegionGrant.objects.create(user=owner, region=region, granted_by=regional_network.admin)
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(owner)
    page = board(client)
    assert page.status_code == 200 and water.name not in page.text
    assert (
        mine.number in page.text
        and hidden.number not in page.text
        and other.number not in page.text
    )
    for key in ("account-tickets", "account-complaints"):
        queue = row(page, key)
        assert queue.count == 1 and listed(client, queue.url) == {mine.pk}
    [org] = page.context["details"]["service"]
    assert org["pk"] == clinic.pk
    for figure in org["counts"]:
        expected = set() if figure["label"] == "Resolved late" else {mine.pk}
        assert figure["count"] == len(expected) and listed(client, figure["url"]) == expected
    grant.revoked_at = timezone.now()
    grant.revoked_by = regional_network.admin
    grant.save()
    assert board(client).status_code == 404
