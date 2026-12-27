"""To decide and its ticket actions through the staff HTTP boundary."""

# ruff: noqa: F811 - shared request-form fixtures
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from accounts.tests.test_grant_ends import give
from approvals import eligibility, work, workflow
from approvals.models import End
from approvals.tests.test_runtime import asked, correct, details, step, threshold, waiting
from desk import emergency
from desk.models import EntryKind, ServiceRequest
from desk.services import STALE
from region_access.models import RegionGrant, RegionPolicy
from request_forms.models import FieldValue
from request_forms.tests.conftest import (  # noqa: F401
    PATIENT_SENTINEL,
    admin,
    agent,
    capable,
    catalog,
    clinic,
    group,
    logistics,
    make_user,
    pickup,
    pickup_category,
    portal_user,
)
from request_forms.tests.test_pages import login
from request_forms.tests.test_values import portal_raise, staff_raise
from teams.models import Team, TeamMembership, TeamPolicy
from tests.page_helpers import table_body

pytestmark = pytest.mark.django_db


def detail(ticket):
    return reverse("desk:request-detail", args=[ticket.pk])


def page(client, url, **params):
    response = client.get(url, params)
    assert response.status_code == 200
    return response.content.decode()


def test_decision_preserves_inputs_then_pins_answers_and_separates_reply(
    client, agent, pickup, capable, portal_user
):
    step(pickup, 1, capable)
    ticket = portal_raise(
        portal_user,
        pickup,
        {
            "count": 1,
            "handling": "Room temperature",
            "patient": PATIENT_SENTINEL,
        },
    )
    login(client, capable)
    ask = waiting(ticket)
    url = reverse("approvals:decide", args=[ask.pk])
    assert url in page(client, detail(ticket))
    assert "Reply to client" in page(client, url)
    data = {"expected_revision": ticket.revision, "outcome": "changes", "reply": "CLIENT-REPLY"}
    response = client.post(url, data)
    assert response.status_code == 200
    assert b"Enter a reason" in response.content and b"CLIENT-REPLY" in response.content
    assert not End.objects.exists()
    data["reason"] = "STAFF-REASON"
    assert client.post(url, data).url == detail(ticket)
    assert ticket.entries.get(body="CLIENT-REPLY").kind == EntryKind.REPLY
    assert not work.todo(capable).exists()
    ticket.refresh_from_db()
    correct(ticket, agent, handling="Frozen")
    body = page(client, detail(ticket))
    assert "Decision made before a correction" in body
    assert "Check the earlier answers" in body
    assert "Room temperature" in body and "Frozen" in body
    assert PATIENT_SENTINEL not in body
    assert "STAFF-REASON" in body
    pickup.fields.filter(key="handling").update(holds_patient_information=True)
    pickup.fields.filter(key="patient").update(holds_patient_information=False)
    body = page(client, detail(ticket))
    for private in ["Room temperature", "Frozen", PATIENT_SENTINEL]:
        assert private not in body
    client.logout()
    login(client, portal_user)
    assert client.get(url).status_code == 403
    assert client.get(reverse("approvals:todo")).status_code == 403
    body = page(client, reverse("portal:request-detail", args=[ticket.number]))
    assert "CLIENT-REPLY" in body
    assert "STAFF-REASON" not in body and "Review 1" not in body


def test_stale_and_repeat_decision_then_withdrawal(client, agent, admin, pickup):
    step(pickup, 1, admin)
    ticket = staff_raise(agent, pickup, {"count": 1})
    login(client, admin)
    ask = waiting(ticket)
    decide = reverse("approvals:decide", args=[ask.pk])
    assert 'name="reply"' not in page(client, decide)
    data = {"expected_revision": ticket.revision, "outcome": "declined", "reason": "Check quantity"}
    correct(ticket, agent, count=2)
    assert STALE in page(client, decide, revision=data["expected_revision"])
    response = client.post(decide, data)
    assert STALE in response.content.decode() and b"Check quantity" in response.content
    assert not End.objects.exists()
    data["expected_revision"] = ticket.revision
    assert client.post(decide, data).status_code == 302
    response = client.post(decide, data)
    assert STALE in response.content.decode() and b"Check quantity" in response.content
    assert End.objects.count() == 1
    ticket.refresh_from_db()
    again = reverse("approvals:ask-again", args=[ask.pk])
    assert again in page(client, detail(ticket))
    assert client.post(again, {"expected_revision": ticket.revision}).status_code == 200
    assert (
        client.post(
            again, {"expected_revision": ticket.revision, "reason": "New details"}
        ).status_code
        == 302
    )
    ticket.refresh_from_db()
    withdraw = reverse("approvals:withdraw", args=[waiting(ticket).pk])
    assert withdraw in page(client, detail(ticket))
    assert (
        client.post(
            withdraw, {"expected_revision": ticket.revision, "reason": "Cancelled"}
        ).status_code
        == 302
    )
    body = page(client, detail(ticket))
    assert all(value in body for value in ["Check quantity", "New details", "Cancelled"])
    assert not work.todo(admin).exists()


def test_queues_and_overdue_follow_assignments_and_team_oversight(
    client, agent, admin, pickup, logistics, monkeypatch
):
    monkeypatch.setattr("approvals.deadlines.due_at", lambda when, *args: when - timedelta(hours=1))
    step(pickup, 1, admin, target_hours=1)
    ticket = staff_raise(agent, pickup, {"count": 1})
    ask = waiting(ticket)
    url = reverse("approvals:todo")
    decide = reverse("approvals:decide", args=[ask.pk])
    assert not work.overdue(work.todo(admin), ask.due_at).exists()
    login(client, admin)
    body = page(client, url, overdue="1", q="Review")
    rows = table_body(body)
    assert ticket.number in rows and "Overdue" in rows
    assert ticket.subject in rows
    assert ticket.number in page(client, url, q=ticket.subject)
    assert ticket.number not in page(client, url, q="No match")
    assert ticket.number not in page(client, url, overdue="invalid")
    record = page(client, detail(ticket))
    assert "Overdue" in record[record.index("<main") : record.index("</main>")]
    client.logout()
    login(client, agent)
    assert ticket.number not in page(client, url)
    assert ticket.number not in page(client, url, q=ticket.subject)
    assert client.get(url, {"team": logistics.pk}).status_code == 404
    assert not work.for_team(agent, logistics).exists()
    assert not work.for_team(agent).exists()
    TeamMembership.objects.create(user=agent, team=logistics, is_lead=True)
    assert list(work.for_team(agent)) == [ask]
    assert ticket.number in page(client, url, team=logistics.pk, overdue="1")
    other = Team.objects.create(name="Dispatch", slug="dispatch")
    assert client.get(url, {"team": other.pk}).status_code == 404
    assert client.get(decide).status_code == 404
    assert client.post(decide, {}).status_code == 404
    assert (
        client.post(
            decide, {"expected_revision": ticket.revision, "outcome": "approved"}
        ).status_code
        == 404
    )
    admin.is_active = False
    admin.save()
    assert "No eligible approver" in page(client, detail(ticket))


@pytest.mark.parametrize("restricted", [True, False])
def test_temporary_work_does_not_expand_team_or_restricted_access(
    client, agent, admin, pickup, restricted
):
    pickup.category.is_restricted = restricted
    pickup.category.save()
    step(pickup, 1, admin)
    ticket = staff_raise(agent, pickup, {"count": 2})
    url = reverse("approvals:todo")
    ask = waiting(ticket)
    decide = reverse("approvals:decide", args=[ask.pk])
    withdraw = reverse("approvals:withdraw", args=[ask.pk])
    RegionPolicy.objects.update_or_create(pk=1, defaults={"is_enabled": True})
    login(client, admin)
    assert ticket.number not in page(client, url, team=ticket.team_id)
    assert client.get(withdraw).status_code == 404
    data = {"expected_revision": ticket.revision, "outcome": "approved"}
    if restricted:
        assert ticket.number not in page(client, url)
        assert client.get(decide).status_code == 404
        assert client.post(decide, data).status_code == 404
    else:
        assert ticket.number in page(client, url)
        body = page(client, detail(ticket))
        assert decide in body and withdraw not in body
        assert client.post(decide, data).url == url
        assert ticket.number not in page(client, url)
        assert client.get(detail(ticket)).status_code == 404


def test_evaluation_history_and_emergency_controls(client, agent, admin, pickup):
    step(pickup, 1, admin, conditions=threshold(pickup))
    step(pickup, 2, admin)
    ticket = staff_raise(agent, pickup, {"count": 2})
    login(client, admin)
    assert "Not needed" in page(client, detail(ticket))
    correct(ticket, agent, count=3)
    steps = work.steps(admin, ticket, emergency=True)
    assert not any(i.decide or i.withdraw or i.ask_again for i in steps)
    assert steps[0].history[0].answers == [("Number of coolers", ["2"])]
    body = page(client, detail(ticket))
    assert "Not needed" in body and "Superseded" in body


def test_decision_only_access_stops_at_the_ticket_and_ends_on_decision(
    client, admin, agent, pickup, portal_user
):
    step(pickup, 1, agent)
    TeamPolicy.objects.create(is_enabled=True)
    RegionPolicy.objects.create(is_enabled=True)
    ticket = portal_raise(portal_user, pickup, {"count": 1, "patient": PATIENT_SENTINEL})
    ask = waiting(ticket)
    assert not asked(ask) and not eligibility.approvers(ask).exists()
    assert not work.todo(agent).exists()
    login(client, agent)
    decide = reverse("approvals:decide", args=[ask.pk])
    assert client.get(detail(ticket)).status_code == 404
    assert client.get(decide).status_code == 404
    RegionGrant.objects.create(user=agent, granted_by=admin)
    assert list(work.todo(agent)) == [ask] and list(eligibility.approvers(ask)) == [agent]
    body = page(client, detail(ticket))
    assert "Assigned work" in body and decide in body
    assert reverse("link_records:request-link-add", args=[ticket.pk]) not in body
    assert reverse("request_details:edit", args=[ticket.number]) not in body
    assert "reply" not in client.get(decide).context["form"].fields
    with pytest.raises(PermissionDenied):
        workflow.decide(**details(ticket, agent), outcome="approved", reply="A separate reply")
    assert not ticket.entries.filter(body="A separate reply").exists()
    give(agent, "use_emergency_access")
    assert reverse("desk:request-emergency", args=[ticket.pk]) not in page(client, detail(ticket))
    assert client.get(reverse("desk:request-emergency", args=[ticket.pk])).status_code == 404
    with pytest.raises(ServiceRequest.DoesNotExist):
        emergency.start(
            actor=agent, ticket_id=ticket.pk, reason="other", explanation="Urgent pickup"
        )
    give(agent, "view_patient_information")
    value = FieldValue.objects.get(filled_form__request=ticket, key="patient")
    reveal = reverse("request_details:reveal", args=[value.pk])
    assert reveal not in page(client, detail(ticket))
    assert client.post(reveal, HTTP_HX_REQUEST="true").status_code == 404
    response = client.post(decide, {"expected_revision": ticket.revision, "outcome": "approved"})
    assert response.url == reverse("approvals:todo")
    assert client.get(detail(ticket)).status_code == 404
    assert not work.todo(agent).exists()
