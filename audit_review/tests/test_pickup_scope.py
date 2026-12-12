"""Schedule activity follows each site's region on every reading and export."""

from datetime import date, time

import pytest

from audit_review.models import Source
from audit_review.sources import ReviewScope, records_for
from clients.models import ClientSite
from core.models import AuditEvent
from locations.models import Region, RegionCountry
from pickups.models import Schedule
from region_access.clients import staff_clients

from .conftest import enable_limits
from .test_workspace import url


@pytest.mark.django_db
def test_a_directory_listing_does_not_grant_every_pickup_at_that_organization(
    client, reviewer, agent, category, clinic
):
    action = "pickups.created"
    events = []
    for country in ("CA", "US"):
        site = ClientSite.objects.create(client=clinic, code=country, name=country, country=country)
        schedule = Schedule.objects.create(
            site=site,
            category=category,
            actor=agent,
            weekdays=[0],
            first_on=date(2026, 1, 5),
            starts_at=time(8),
            ends_at=time(9),
            time_zone="America/Toronto",
            reason="Administrative appointment",
        )
        events.append(
            AuditEvent.objects.create(
                actor=agent,
                object_type=Schedule._meta.label_lower,
                object_id=str(schedule.pk),
                action=action,
            )
        )
    assert not records_for(Source.CHANGES, None).filter(action=action).exists()
    client.force_login(reviewer)
    response = client.get(url("changes", action=action))
    assert response.context["total"] == 2
    export_url = response.context["export_url"]
    scope = ReviewScope(reviewer)
    assert scope.uses().filter(filters__action=action).exists()
    assert not records_for(Source.USES, None).filter(filters__action=action).exists()

    region = Region.objects.create(name="Northern offices")
    RegionCountry.objects.create(region=region, country="CA")
    enable_limits(reviewer, region)
    assert staff_clients(reviewer).filter(pk=clinic.pk).exists()
    assert list(scope.changes().filter(action=action)) == [events[0]]
    assert not scope.uses().filter(filters__action=action).exists()
    assert client.get(url("changes", action=action)).context["total"] == 1
    assert client.get(export_url).content.count(b"Pickups created") == 1
