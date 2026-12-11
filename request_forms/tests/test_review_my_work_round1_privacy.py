"""Count a ticket carrying a patient-marked answer and a person-level link, as its assignee."""

import json
import logging

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from core import dashboard_settings
from core.models import AccessRecord, AuditEvent
from desk import services
from links.services import add_link
from links.tests.conftest import lis as lis
from request_forms.tests.test_pages import raised
from teams.models import TeamMembership


@pytest.mark.django_db
def test_counting_a_ticket_keeps_its_form_and_link_values_out_of_the_dashboard(
    client, pickup, portal_user, capable, lis, caplog
):
    answer = "example patient marked answer"
    identifier = "example-person-lookup"
    subject = "Example courier pickup on a rainy day"
    capable.groups.add(Group.objects.get_or_create(name="admin")[0])
    ticket = raised(portal_user, pickup, {"count": 2, "patient": answer}, subject=subject)
    TeamMembership.objects.create(team=ticket.team, user=capable)
    services.take(actor=capable, request=ticket, expected_revision=ticket.revision)
    add_link(
        actor=capable,
        request_id=ticket.pk,
        system=lis,
        record_type="patient",
        identifier=identifier,
    )
    client.force_login(capable)
    previous_records = AccessRecord.objects.count()
    caplog.clear()
    with caplog.at_level(logging.INFO):
        result = client.get(reverse("dashboard"), {"dashboard": "my-work"})
        assert result.status_code == 200
        counts = {item.row.key: item.count for item in result.context["queues"]}
        assert counts["my-open"] == counts["waiting-for-answer"] == 1
        assert 'id="dashboard-definitions"' in result.text
        assert AccessRecord.objects.count() == previous_records
        saved = client.post(
            reverse("dashboard-settings"),
            {
                "complaint_days": "5",
                "waiting_on_client_days": 10,
                "expected_revision": 0,
                "reason": "Example follow-up interval",
            },
        )
        assert saved.status_code == 302
    event = AuditEvent.objects.get(action=dashboard_settings.ACTION)
    assert event.before == {"waiting_on_client_days": 7}
    assert event.after == {"waiting_on_client_days": 10}
    payload = json.dumps([event.reason, event.before, event.after])
    for value in (answer, identifier, subject):
        assert value not in result.text  # includes all hrefs and the closed Definitions sheet
        assert value not in caplog.text
        assert value not in payload
