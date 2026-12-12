"""Site schedule pages keep directory and ticket access separate."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from clients.models import Client, ClientSite
from clients.tests.conftest import make_user as make_user
from desk.models import ServiceRequest
from locations.models import Region, RegionCountry
from pickups.calendar import window
from pickups.models import Escalation, Occurrence, Outcome, PickupStatus, Schedule, Stop
from region_access.models import RegionGrant, RegionPolicy
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership, TeamPolicy

pytestmark = pytest.mark.django_db


@pytest.fixture
def site():
    office = Client.objects.create(name="Example Offices", country="CA")
    return ClientSite.objects.create(client=office, name="Front desk")


@pytest.fixture
def manager(client, make_user):
    actor = make_user("office-manager", "client_services")
    client.force_login(actor)
    return actor


@pytest.fixture
def data():
    group = RequestCategory.objects.create(name="Administration", key="administration")
    category = RequestCategory.objects.create(key="letters", name="Letters", parent=group)
    tomorrow = timezone.now().date() + timedelta(days=1)
    return {
        "category": category.pk,
        "time_zone": "UTC",
        "weekdays": [0, 2],
        "first_on": tomorrow.isoformat(),
        "last_on": "",
        "starts_at": "09:30",
        "ends_at": "10:30",
        "reason": "Weekly office correspondence",
    }


def url(site, action="site", *extra):
    return reverse(f"pickups:{action}", args=[site.client_id, site.pk, *extra])


def test_create_and_stop(client, site, manager, data, settings):
    directory = client.get(reverse("clients:client-detail", args=[site.client_id]))
    assert url(site) in directory.content.decode()
    empty = client.get(url(site))
    assert b"No standing pickups" in empty.content
    assert url(site, "create") in empty.content.decode()
    form = client.get(url(site, "create"))
    assert form.context["form"]["time_zone"].value() == settings.TIME_ZONE
    assert b"Monday" in form.content and b"Letters" in form.content
    invalid = client.post(url(site, "create"), data | {"ends_at": "08:00"})
    assert "ends_at" in invalid.context["form"].errors
    assert data["reason"] in invalid.content.decode()
    assert not Schedule.objects.exists()
    assert client.post(url(site, "create"), data).url == url(site)
    schedule = Schedule.objects.get()
    stop = url(site, "stop", schedule.pk)
    page = client.get(url(site)).content.decode()
    assert "Monday, Wednesday" in page and "09:30–10:30" in page
    assert data["reason"] in page and stop in page
    assert b"Stop standing pickup" in client.get(stop).content
    assert "reason" in client.post(stop, {"reason": " "}).context["form"].errors
    assert not Stop.objects.exists()
    site.is_active = False
    site.save()
    inactive = client.get(url(site)).content.decode()
    assert url(site, "create") not in inactive and stop in inactive
    assert client.post(url(site, "create"), data).status_code == 404
    assert client.post(stop, {"reason": "Office closed"}).url == url(site)
    history = client.get(url(site)).content.decode()
    assert history.index(data["reason"]) < history.index("Office closed")
    assert "Stopped" in history and stop not in history


def test_manager_only_and_nested(client, site, data, manager, make_user):
    client.post(url(site, "create"), data)
    schedule = Schedule.objects.get()
    stop = url(site, "stop", schedule.pk)
    other = ClientSite.objects.create(client=site.client, name="Other office")
    assert client.post(url(other, "stop", schedule.pk), data).status_code == 404
    wrong = Client.objects.create(name="Another organization")
    assert client.get(reverse("pickups:site", args=[wrong.pk, site.pk])).status_code == 404
    client.force_login(make_user("reader", "technical"))
    page = client.get(url(site))
    assert data["reason"] in page.content.decode()
    assert stop not in page.content.decode() and url(site, "create") not in page.content.decode()
    for path in (url(site, "create"), stop):
        assert client.get(path).status_code == 403
        assert client.post(path, data).status_code == 403
    client.force_login(make_user("office", client=site.client))
    for path in (url(site), url(site, "create"), stop):
        assert client.get(path).status_code == 403
    assert Schedule.objects.count() == 1 and not Stop.objects.exists()


def test_directory_visibility_uses_each_sites_country(client, manager, site, data):
    other = ClientSite.objects.create(client=site.client, country="US", name="Branch")
    region = Region.objects.create(name="North")
    RegionCountry.objects.create(region=region, country="CA")
    RegionGrant.objects.create(region=region, user=manager, granted_by=manager)
    RegionPolicy.objects.create(is_enabled=True)
    page = client.get(reverse("clients:client-detail", args=[site.client_id])).content.decode()
    assert url(site) in page and url(other) not in page
    assert client.get(url(other)).status_code == 404
    assert client.post(url(other, "create"), data).status_code == 404
    assert not Schedule.objects.exists()


def test_paginate_only_readable_tickets_and_show_current_outcome(client, manager, site, data):
    client.post(url(site, "create"), data | {"weekdays": list(range(7))})
    schedule = Schedule.objects.get()
    team = Team.objects.create(name="Office", slug="office")
    other = Team.objects.create(name="Other", slug="other")
    TeamMembership.objects.create(team=team, user=manager)
    TeamPolicy.objects.create(is_enabled=True)
    for i in range(22):
        day = schedule.first_on + timedelta(days=i)
        starts_at, ends_at = window(schedule, day)
        ticket = ServiceRequest.objects.create(
            client=site.client,
            site=site,
            team=other if i == 21 else team,
            category=schedule.category,
            created_by=manager,
            channel="internal",
            subject="Office correspondence",
            number=f"REQ-{100000 + i}",
        )
        visit = Occurrence.objects.create(
            ticket=ticket,
            schedule=schedule,
            actor=manager,
            service_date=day,
            starts_at=starts_at,
            ends_at=ends_at,
        )
        if i >= 20:
            Outcome.objects.create(
                occurrence=visit,
                revision=1,
                actor=manager,
                reason="Office decision",
                status=PickupStatus.CANCELLED if i == 21 else PickupStatus.COLLECTED,
            )
        elif i == 19:
            Escalation.objects.create(occurrence=visit, actor=manager, recipient_count=0)
            for revision, status in enumerate(
                [PickupStatus.CANCELLED, PickupStatus.COLLECTED], start=1
            ):
                Outcome.objects.create(
                    occurrence=visit,
                    actor=manager,
                    revision=revision,
                    reason="Office decision",
                    status=status,
                )
    first = client.get(url(site))
    page = first.content.decode()
    assert first.context["tickets"].paginator.count == 21
    assert "REQ-100021" not in page and "<td>Cancelled</td>" not in page
    assert "<td>Collected</td>" in page and "Office decision" not in page
    assert "Missed · Collected" in page and "Missed · Cancelled" not in page
    assert page.index("REQ-100020") < page.index("REQ-100019")
    assert "REQ-100000" not in page and "Next page" in page
    assert b"REQ-100000" in client.get(url(site), {"page": 2}).content


def test_category_no_longer_available(client, manager, site, data):
    client.post(url(site, "create"), data)
    RequestCategory.objects.filter(pk=data["category"]).update(is_active=False)
    assert b"Category unavailable" in client.get(url(site)).content
    form = client.get(url(site, "create"))
    assert b"No ticket categories available" in form.content
    assert "category" in client.post(url(site, "create"), data).context["form"].errors
    assert Schedule.objects.count() == 1
