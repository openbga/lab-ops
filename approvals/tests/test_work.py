"""To decide and its ticket actions through the staff HTTP boundary."""

# ruff: noqa: F811 - shared request-form fixtures
from datetime import timedelta

import pytest
from django.urls import reverse

from approvals import work
from approvals.models import End
from approvals.tests.test_runtime import correct, step, threshold, waiting
from desk.models import EntryKind
from desk.services import STALE
from region_access.models import RegionPolicy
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
from teams.models import Team, TeamMembership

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
    assert ticket.number in body and "Overdue" in body
    assert ticket.number not in page(client, url, q="No match")
    assert ticket.number not in page(client, url, overdue="invalid")
    assert "Overdue" in page(client, detail(ticket))
    client.logout()
    login(client, agent)
    assert ticket.number not in page(client, url)
    assert client.get(url, {"team": logistics.pk}).status_code == 404
    assert not work.for_team(agent, logistics).exists()
    assert not work.for_team(agent).exists()
    TeamMembership.objects.create(user=agent, team=logistics, is_lead=True)
    assert list(work.for_team(agent)) == [ask]
    assert ticket.number in page(client, url, team=logistics.pk, overdue="1")
    assert (
        client.get(url, {"team": Team.objects.exclude(pk=logistics.pk).first().pk}).status_code
        == 404
    )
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
