"""One staff ticket, one office window, and the narrower client view."""

import pytest
from django.test import Client
from django.urls import reverse

from clients.models import PortalAccess
from core.models import AccessKind, AccessRecord
from desk.models import ServiceRequest, Status
from desk.tests.conftest import make_user as make_user
from desk.tests.test_contract import set_status
from desk.tests.test_emergency_restricted import grant, opened
from desk.tests.test_portal import main
from pickups.escalation import escalate_missed
from pickups.outcomes import portal_pickup
from teams.models import Team, TeamMembership, TeamPolicy
from ticket_tasks.models import Task

from .test_outcomes import REASON, decide
from .test_outcomes import pickup as pickup

pytestmark = pytest.mark.django_db
WINDOW = "09:00–10:00 America/New_York"


def detail(ticket):
    return reverse("desk:request-detail", args=[ticket.pk])


def action(ticket):
    return reverse("pickups:outcome", args=[ticket.pk])


def test_form_and_fallback_keep_input_scope_revision_and_queue(client, pickup):
    ticket = set_status(pickup.ticket, Status.CLOSED)
    actor = pickup.schedule.actor
    client.force_login(actor)
    for headers in ({}, {"X-VR-Ticket-Pane": "1"}):
        html = main(client.get(detail(ticket), {"list": "view=all"}, headers=headers))
        assert WINDOW in html and ticket.pickup_occurrence.service_date.isoformat() in html
        assert "Pending" in html and f"{action(ticket)}?list=view%3Dall" in html
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET, account=actor, ticket_id=ticket.pk)
    before = reads.count()
    page = client.get(
        action(ticket), {"list": "view=all"}, headers={"X-VR-Ticket-Revision": str(ticket.revision)}
    )
    assert reads.count() == before + 1
    assert "no-store" in page["Cache-Control"]
    assert "Record pickup" in main(page) and "Only staff can see" in main(page)
    assert page.context["cancel_url"] == detail(ticket) + "?list=view%3Dall"
    assert b'value="pending"' not in page.content
    data = {**page.context["form"].initial, "list": "view=all", "status": "collected"}
    refused = client.post(action(ticket), data)
    assert "reason" in refused.context["form"].errors
    assert refused.context["form"]["status"].value() == "collected"
    data["reason"] = REASON
    repeated = client.post(action(ticket), {**data, "status": ["cancelled", "collected"]})
    assert "Submit one value per field" in main(repeated)
    assert not pickup.outcomes.exists()
    saved = client.post(action(ticket), data)
    assert saved.url == page.context["cancel_url"]
    stale = client.post(action(ticket), {**data, "reason": "Retain my text."})
    assert "Retain my text." in main(stale) and "ticket changed" in main(stale)
    assert stale.context["form"]["status"].value() == "collected"
    correction = client.get(action(ticket))
    assert REASON in main(correction) and 'value="pending"' in main(correction)
    corrected = client.post(
        action(ticket),
        {**correction.context["form"].initial, "status": "pending", "reason": "Wrong office."},
    )
    assert corrected.url == detail(ticket)
    assert pickup.outcomes.count() == 2
    assert "Pickup changed from Collected to Pending" in main(client.get(detail(ticket)))


@pytest.mark.parametrize("pickup", [-1], indirect=True)
def test_missed_before_job_and_after_late_decision_staff_export_and_history(
    client, pickup, make_user
):
    ticket = pickup.ticket
    client.force_login(pickup.schedule.actor)
    page = main(client.get(detail(ticket)))
    assert "Missed" in page and "Pickup notices" not in page
    assert escalate_missed(pickup.ends_at)["missed"] == 1
    ticket.refresh_from_db()
    decide(pickup)
    ticket.refresh_from_db()
    page = main(client.get(detail(ticket)))
    assert "Missed · Collected" in page and "No recipients" in page
    assert "Pickup window missed" in page
    report = client.post(
        reverse("desk:request-export", args=[ticket.pk]),
        {"expected_revision": ticket.revision, "format": "html"},
    )
    html = b"".join(report.streaming_content).decode()
    assert "Missed · Collected" in html and WINDOW in html
    assert "0 recipients" in html and REASON in html and pickup.schedule.reason not in html
    client.force_login(make_user("office_lead", "supervisor"))
    history = main(client.get(reverse("desk:request-history", args=[ticket.pk])))
    assert "Ticket pickup changed" in history and "Ticket pickup missed" in history
    assert "Collected" in history and "Pickup notices" in history
    assert REASON not in history


@pytest.mark.parametrize("pickup", [-1], indirect=True)
def test_site_portal_sees_only_window_and_outcome_even_when_missed(client, pickup, make_user):
    ticket = pickup.ticket
    member = pickup.schedule.actor
    TeamMembership.objects.create(user=member, team=ticket.team, is_lead=True)
    assert escalate_missed(pickup.ends_at)["notices"] == 1
    ticket.refresh_from_db()
    decide(pickup, "cancelled")
    client.force_login(member)
    assert "Queued for 1 recipient" in main(client.get(detail(ticket)))
    reader = make_user("office_reader", client=ticket.client)
    client.force_login(reader)
    url = reverse("portal:request-detail", args=[ticket.number])
    assert client.get(url).status_code == 404
    access = PortalAccess.objects.create(user=reader, client=ticket.client)
    access.sites.add(ticket.site)
    page = main(client.get(url))
    assert WINDOW in page and "Missed · Cancelled" in page
    for hidden in (
        "Pickup notices",
        "Queued for",
        "Record pickup",
        "Pickup changed",
        member.username,
        pickup.schedule.reason,
        REASON,
    ):
        assert hidden not in page
    assert client.get(action(ticket)).status_code == 403
    assert client.post(action(ticket), {}).status_code == 403
    access.sites.clear()
    assert portal_pickup(actor=reader, ticket=ticket) is None
    assert client.get(url).status_code == 404


@pytest.mark.parametrize("emergency", [True, False])
def test_temporary_read_never_discloses_pickup_or_timeline(client, pickup, make_user, emergency):
    ticket = pickup.ticket
    decide(pickup)
    reader = make_user("office_reader", "client_services")
    if emergency:
        ticket.category.is_restricted = True
        ticket.category.save()
        grant(reader, "use_emergency_access")
        opened(reader, ticket)
    else:
        team = Team.objects.create(slug="reviewers", name="Reviewers")
        TeamMembership.objects.create(user=reader, team=team)
        Task.objects.create(
            ticket=ticket,
            title="Review office hours",
            team=team,
            assignee=reader,
            created_by=pickup.schedule.actor,
        )
        TeamPolicy.objects.create(is_enabled=True)
    client.force_login(reader)
    for headers in ({}, {"X-VR-Ticket-Pane": "1"}):
        page = client.get(detail(ticket), headers=headers)
        assert page.status_code == 200 and page.context["read_only"]
        assert "Pickup changed" not in main(page) and "Pickup window" not in main(page)
        assert action(ticket) not in main(page)
    assert client.get(action(ticket)).status_code == 404
    assert client.post(action(ticket), {}).status_code == 404


def test_ordinary_tickets_and_csrf(pickup, client):
    ticket = pickup.ticket
    staff = pickup.schedule.actor
    ordinary = ServiceRequest.objects.create(
        created_by=staff,
        number="REQ-000701",
        subject="Other office request",
        category=ticket.category,
        team=ticket.team,
        site=ticket.site,
        client=ticket.client,
    )
    client.force_login(staff)
    assert "Pickup window" not in main(client.get(detail(ordinary)))
    assert client.get(action(ordinary)).status_code == 404
    assert client.post(action(ordinary), {}).status_code == 404
    browser = Client(enforce_csrf_checks=True)
    browser.force_login(staff)
    assert browser.post(action(ticket), {}).status_code == 403
