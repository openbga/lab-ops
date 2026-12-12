"""Client approval forms from both sides of the ticket."""

# ruff: noqa: F811 - shared request form fixtures
import pytest
from django.urls import reverse

from approvals import workflow
from approvals.models import End
from approvals.tests.test_runtime import correct, details, step, waiting
from approvals.tests.test_work import detail, page
from clients.models import PortalAccess
from core.models import AccessKind, AccessRecord
from desk.models import Channel, EntryKind
from desk.services import STALE, create_request
from request_forms.models import Audience
from request_forms.tests.conftest import (  # noqa: F401
    admin,
    agent,
    catalog,
    clinic,
    colleague,
    group,
    logistics,
    make_user,
    other_org,
    outsider,
    pickup,
    pickup_category,
    portal_user,
)
from request_forms.tests.test_pages import login
from request_forms.tests.test_values import portal_raise, staff_raise
from teams.models import TeamPolicy

pytestmark = pytest.mark.django_db


def grant(*users):
    PortalAccess.objects.filter(user__in=users).update(approve_organization=True)


def portal(ticket):
    return reverse("portal:request-detail", args=[ticket.number])


def action(name, obj):
    return reverse(f"client_approvals:{name}", args=[obj.pk])


def test_portal_approval_is_current_and_only_exposes_the_client_request(
    client, pickup, agent, clinic, portal_user, colleague, outsider
):
    grant(portal_user, outsider)
    pickup.fields.filter(key="count").update(whole_number=False, label="Shipping allowance")
    step(pickup, 1, agent)
    step(pickup, 2, client_approval=True, amount_field=pickup.fields.get(key="count"))
    step(pickup, 3, agent)
    ticket = staff_raise(
        agent, pickup, {"count": "7.25", "courier": "PRIVATE-COURIER"}, client=clinic
    )
    internal = waiting(ticket)
    queued = ticket.approval_attempts.get(slot__position=2)
    login(client, portal_user)
    assert "Review 2" not in page(client, portal(ticket))
    for attempt in (internal, queued):
        assert client.get(action("decide", attempt)).status_code == 404
    workflow.decide(**details(ticket, agent), outcome="approved", reason="STAFF-ONLY")
    ticket.refresh_from_db()
    ask = waiting(ticket)
    url = action("decide", ask)
    body = page(client, portal(ticket))
    assert f"{url}?revision={ticket.revision}" in body
    dialog = page(client, url)
    assert "vr-portal" in dialog and 'name="reply"' not in dialog
    for text in (body, dialog):
        assert "Review 2" in text and "Shipping allowance" in text and "7.25" in text
        for hidden in ("STAFF-ONLY", "PRIVATE-COURIER", "Review 1", "Review 3", agent.username):
            assert hidden not in text
    assert (
        AccessRecord.objects.filter(
            account=portal_user, ticket_id=ticket.pk, kind=AccessKind.TICKET
        ).count()
        == 3
    )
    data = {"expected_revision": ticket.revision, "outcome": "approved", "reason": "Budget agreed"}
    for user in (colleague, outsider):
        client.logout()
        login(client, user)
        if user == colleague:
            assert "Review 2" not in page(client, portal(ticket))
        assert client.get(url).status_code == 404
        assert client.post(url, data).status_code == 404
    client.logout()
    login(client, agent)
    assert client.post(url, data).status_code == 403
    assert client.post(reverse("approvals:decide", args=[ask.pk]), data).status_code == 404
    assert client.get(action("record-external", ask)).status_code == 404
    assert action("record-external", ask) not in page(client, detail(ticket))
    client.logout()
    login(client, portal_user)
    assert client.get(action("record-external", ask)).status_code == 403
    assert client.get(action("request-change", ticket)).status_code == 403
    invalid = client.post(url, dict(data, outcome="changes"))
    assert invalid.status_code == 200 and b"Budget agreed" in invalid.content
    assert client.post(url, dict(data, reason="   ")).context["form"].has_error("reason")
    assert not End.objects.filter(attempt=ask).exists()
    assert client.post(url, data).url == portal(ticket)
    assert End.objects.get(attempt=ask).actor == portal_user
    assert client.post(url, data).status_code == 404
    body = page(client, portal(ticket))
    assert "Budget agreed" not in body and "Review 2" not in body and "Review 3" not in body


def test_portal_requires_live_authority_and_current_visible_amount(
    client, agent, pickup, portal_user, colleague
):
    grant(portal_user, colleague)
    number = pickup.fields.get(key="count")
    step(pickup, 1, client_approval=True, amount_field=number)
    ticket = portal_raise(portal_user, pickup, {"count": 1})
    ask = waiting(ticket)
    url = action("decide", ask)
    login(client, portal_user)
    assert url not in page(client, portal(ticket))
    assert client.get(url).status_code == 404
    client.logout()
    login(client, colleague)
    data = {"expected_revision": ticket.revision, "outcome": "declined", "reason": "Too many"}
    correct(ticket, agent, count=12)
    assert STALE in page(client, url, revision=data["expected_revision"])
    refused = client.post(url, data)
    assert STALE in refused.content.decode() and b"Too many" in refused.content
    assert b"Send decision</button>" not in refused.content
    data["expected_revision"] = ticket.revision
    assert "12" in page(client, url)
    pickup.fields.filter(pk=number.pk).update(audience=Audience.STAFF)
    assert url not in page(client, portal(ticket))
    assert client.get(url).status_code == 404
    assert client.post(url, data).status_code == 404
    client.logout()
    login(client, agent)
    assert "A decision needs a current amount the client can see." in page(client, detail(ticket))
    pickup.fields.filter(pk=number.pk).update(audience=Audience.CLIENT)
    client.logout()
    login(client, colleague)
    assert url in page(client, portal(ticket))
    PortalAccess.objects.filter(user=colleague).update(approve_organization=False)
    assert client.post(url, data).status_code == 404
    assert not End.objects.exists()


def test_staff_change_without_form_and_decision_received_elsewhere(
    client, agent, admin, pickup_category, clinic, portal_user
):
    ticket = create_request(
        actor=agent,
        category=pickup_category,
        client=clinic,
        subject="Dispatch change",
        first_entry_kind=EntryKind.NOTE,
        first_entry_body="Private dispatch note",
        channel=Channel.PHONE,
    )
    login(client, agent)
    url = action("request-change", ticket)
    assert url in page(client, detail(ticket))
    change = {"expected_revision": ticket.revision, "name": "New dispatch date"}
    assert client.post(url, change).context["form"].has_error("instructions")
    change["instructions"] = "Do you agree to a Tuesday dispatch?"
    assert client.post(url, change).url == detail(ticket)
    ticket.refresh_from_db()
    ask = waiting(ticket)
    record = action("record-external", ask)
    body = page(client, detail(ticket))
    assert record in body and "No eligible client approver" in body
    assert "New dispatch date" in page(client, record)
    data = {"expected_revision": ticket.revision, "outcome": "declined", "reason": "Client away"}
    refused = client.post(record, data)
    assert set(refused.context["form"].errors) == {"received_from", "received_via"}
    data.update(received_from="Example Coordinator", received_via="Telephone")
    grant(portal_user)
    assert client.post(record, data).status_code == 404
    PortalAccess.objects.filter(user=portal_user).update(approve_organization=False)
    assert client.post(record, data).url == detail(ticket)
    assert End.objects.get().actor == agent
    body = page(client, detail(ticket))
    assert url not in body and record not in body
    for value in ("Example Coordinator", "Telephone", "Client away"):
        assert value in body
    client.logout()
    login(client, portal_user)
    body = page(client, portal(ticket))
    assert "Declined" in body
    for hidden in ("Example Coordinator", "Telephone", "Client away", "New dispatch date"):
        assert hidden not in body
    client.logout()
    login(client, admin)
    ticket.refresh_from_db()
    workflow.ask_again(**details(ticket, admin, ask), reason="Another option")
    body = page(client, detail(ticket))
    assert "Received from Example Coordinator via Telephone" in body


def test_temporary_staff_assignment_does_not_grant_client_approval_actions(
    client, agent, pickup, portal_user
):
    step(pickup, 1, agent)
    step(pickup, 2, client_approval=True)
    TeamPolicy.objects.create(is_enabled=True)
    ticket = portal_raise(portal_user, pickup, {"count": 1})
    login(client, agent)
    body = page(client, detail(ticket))
    assert reverse("approvals:decide", args=[waiting(ticket).pk]) in body
    url = action("request-change", ticket)
    assert url not in body and client.get(url).status_code == 404
    assert (
        client.post(
            url,
            {
                "expected_revision": ticket.revision,
                "name": "Dispatch",
                "instructions": "Can we move dispatch?",
            },
        ).status_code
        == 404
    )
    ticket = workflow.decide(**details(ticket, agent), outcome="approved")
    url = action("record-external", waiting(ticket))
    assert client.get(url).status_code == 404
    assert (
        client.post(
            url,
            {
                "expected_revision": ticket.revision,
                "outcome": "approved",
                "reason": "Within budget",
                "received_from": "Clinic coordinator",
                "received_via": "Phone",
            },
        ).status_code
        == 404
    )
    assert not End.objects.filter(attempt=waiting(ticket)).exists()
