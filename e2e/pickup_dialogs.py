"""Use a real generated pickup for the outcome dialog, with the next window still open."""

from datetime import UTC, datetime, time, timedelta

from django.urls import reverse
from django.utils import timezone


def pickup_surfaces() -> dict[str, dict[str, str]]:
    from accounts.models import User
    from clients.models import ClientSite
    from pickups.jobs import run_pickups
    from pickups.services import create_schedule
    from taxonomy.models import RequestCategory

    location = ClientSite.objects.get(client__account_number="EXCLIN", code="MAIN")
    day = timezone.now().date() + timedelta(days=1)
    schedule = create_schedule(
        actor=User.objects.get(username="demo_admin"),
        client_id=location.client_id,
        site_id=location.pk,
        category_id=RequestCategory.objects.get(key="pickup").pk,
        weekdays=[day.weekday()],
        first_on=day,
        last_on=None,
        starts_at=time(9),
        ends_at=time(10),
        time_zone="UTC",
        reason="Weekly office correspondence.",
    )
    run_pickups(now=datetime.combine(day, time(9), tzinfo=UTC))
    occurrence = schedule.occurrences.get(service_date=day)
    site = [location.client_id, location.pk]
    return {
        "demo_admin": {
            "pickups:create": reverse("pickups:create", args=site),
            "pickups:stop": reverse("pickups:stop", args=[*site, schedule.pk]),
            "pickups:outcome": reverse("pickups:outcome", args=[occurrence.ticket_id]),
        }
    }
