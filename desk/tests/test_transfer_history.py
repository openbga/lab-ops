"""The history records the calendar at transfer, even after a later calendar edit."""

from datetime import UTC, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from desk import services
from service_levels.models import BusinessCalendar, ServiceTarget

from .test_contract import new_request
from .test_portal import main


@pytest.mark.django_db
def test_history_retains_the_calendar_and_changed_deadline(
    regional_network, client, make_user, category, monkeypatch
):
    supervisor = make_user("history_supervisor", "supervisor")
    now = datetime(2026, 11, 16, 13, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: now)
    destination = regional_network.teams["CENTRAL"]
    for name, zone, code in [
        ("Morning", "America/New_York", "MAIN"),
        ("Afternoon", "Europe/Paris", "CENTRAL"),
    ]:
        calendar = BusinessCalendar.objects.create(
            name=name,
            timezone=zone,
            hours={"mon": [["08:00", "15:00"]], "tue": [["08:00", "15:00"]]},
        )
        ServiceTarget.objects.create(
            name=name,
            calendar=calendar,
            laboratory=regional_network.laboratories[code],
            resolution_minutes=240,
        )
    ticket = new_request(supervisor, category)
    now += timedelta(hours=1)
    services.assign(
        actor=supervisor,
        request=ticket,
        expected_revision=ticket.revision,
        team=destination,
        reason="Regional coverage",
    )
    BusinessCalendar.objects.filter(name="Afternoon").update(name="Revised", timezone="UTC")
    client.force_login(supervisor)
    history = main(client.get(reverse("desk:request-history", args=[ticket.pk])))
    assert "Service calendar" in history
    assert "Morning (America/New_York)" in history
    assert "Afternoon (Europe/Paris)" in history
    assert "Resolution due" in history
    assert "2026-11-17" in history
    assert "Regional coverage" in history
