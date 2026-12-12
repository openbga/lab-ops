"""Ordinary staff review a specific pair before closing one ticket."""

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from desk import services
from desk.models import EntryKind, Status
from teams.models import TeamMembership

from .test_contract import new_request, set_status
from .test_emergency_restricted import grant, opened

pytestmark = pytest.mark.django_db


@pytest.fixture
def pair(agent, category, clinic, client):
    client.force_login(agent)
    return (
        new_request(agent, category, client=clinic, subject="Repeated call"),
        new_request(agent, category, client=clinic, subject="Initial call"),
    )


def action(ticket):
    return reverse("desk:request-duplicate", args=[ticket.pk])


def lookup(client, ticket, number):
    return client.post(action(ticket), {"number": number, "expected_revision": ticket.revision})


def confirmation(client, ticket, continuing):
    page = lookup(client, ticket, continuing.number)
    return {"review": page.context["form"]["review"].value(), "reason": "Same call."}


def test_review_then_confirm_once_with_list_context(client, pair):
    ticket, continuing = pair
    url = action(ticket)
    start = client.get(url, {"list": "view=all", "number": continuing.number})
    assert start.status_code == 200
    assert "no-store" in start["Cache-Control"]
    assert continuing.subject.encode() not in start.content
    record = reverse("desk:request-detail", args=[ticket.pk]) + "?list=view%3Dall"
    assert start.context["cancel_url"] == record
    review = client.post(
        url, {**start.context["form"].initial, "list": "view=all", "number": continuing.number}
    )
    assert review.context["cancel_url"] == record
    assert "no-store" in review["Cache-Control"]
    html = review.content.decode()
    assert html.index("Closes") < html.index(ticket.subject) < html.index("Continues")
    assert html.index("Continues") < html.index(continuing.subject)
    assert continuing.number in html and ticket.number in html
    data = {**review.context["form"].initial, "list": "view=all"}
    refused = client.post(url, {**data, "reason": "  "})
    assert refused.context["form"].errors["reason"]
    assert refused.context["form"]["review"].value() == data["review"]
    ticket.refresh_from_db()
    assert ticket.status == Status.OPEN
    data["reason"] = "Same call."
    assert client.post(url, data).url == record
    ticket.refresh_from_db()
    continuing.refresh_from_db()
    assert ticket.status == Status.CLOSED and ticket.duplicate_of == continuing
    assert continuing.status == Status.OPEN
    saved = continuing.revision
    assert client.post(url, data).context["stale"]
    continuing.refresh_from_db()
    assert continuing.revision == saved


def test_review_must_belong_to_this_actor_and_ticket(
    client, pair, agent, category, clinic, make_user
):
    ticket, continuing = pair
    other = new_request(agent, category, client=clinic)
    data = confirmation(client, ticket, continuing)
    assert client.post(action(other), data).status_code == 403
    assert client.post(action(ticket), {**data, "review": data["review"] + "x"}).status_code == 403
    repeated = {**data, "review": [data["review"], data["review"]]}
    assert client.post(action(ticket), repeated).status_code == 403
    client.force_login(make_user("another", "client_services"))
    assert client.post(action(ticket), data).status_code == 403
    for record in (ticket, continuing, other):
        record.refresh_from_db()
        assert record.status == Status.OPEN


def test_full_number_same_organization_and_nonclosed_required(client, pair, agent, category, water):
    ticket, continuing = pair
    other = new_request(agent, category, client=water, subject="Separate inquiry")
    for number in (str(continuing.pk), continuing.number[:-1], "REQ-"):
        form = lookup(client, ticket, number).context["form"]
        assert form.errors["number"] and form["number"].value() == number
    refusal = lookup(client, ticket, other.number)
    assert (
        refusal.context["form"].errors
        == lookup(client, ticket, "REQ-999999").context["form"].errors
    )
    assert other.subject.encode() not in refusal.content
    assert other.number.encode() not in refusal.content
    assert b"Your entries were kept" not in refusal.content
    assert lookup(client, ticket, ticket.number).context["form"].errors["number"]
    set_status(continuing, Status.CLOSED)
    assert lookup(client, ticket, continuing.number).context["form"].errors["number"]
    for unavailable in (continuing, new_request(agent, category)):
        assert client.get(action(unavailable)).status_code == 403
        assert lookup(client, unavailable, ticket.number).status_code == 403


def test_ordinary_scope_required_for_both_even_after_review(
    client, pair, agent, privacy_category, clinic, clinic_portal, make_user, join
):
    ticket, _ = pair
    restricted = new_request(
        make_user("manager", "admin"), privacy_category, client=clinic, subject="Private issue"
    )
    join(agent, restricted.team)
    data = confirmation(client, ticket, restricted)
    TeamMembership.objects.filter(team=restricted.team, user=agent).delete()
    grant(agent, "use_emergency_access")
    opened(agent, restricted)
    assert client.get(action(restricted)).status_code == 404
    refused = lookup(client, ticket, restricted.number)
    assert (
        refused.context["form"].errors
        == lookup(client, ticket, "REQ-999999").context["form"].errors
    )
    for response in (
        refused,
        client.post(action(ticket), data),
        client.post(action(ticket), {**data, "reason": ""}),
    ):
        assert restricted.subject.encode() not in response.content
        assert restricted.number.encode() not in response.content
        assert data["review"].encode() not in response.content
    client.force_login(clinic_portal)
    assert client.get(action(ticket)).status_code == 403
    assert lookup(client, ticket, restricted.number).status_code == 403
    ticket.refresh_from_db()
    assert ticket.status == Status.OPEN


@pytest.mark.parametrize("changed", [0, 1])
def test_stale_review_keeps_reason_and_original_binding(client, agent, pair, changed):
    ticket, continuing = pair
    data = confirmation(client, ticket, continuing)
    services.add_entry(
        actor=agent,
        request=pair[changed],
        expected_revision=pair[changed].revision,
        kind=EntryKind.NOTE,
        body="Called again.",
    )
    for reason in ("", "Same call."):
        refused = client.post(action(ticket), {**data, "reason": reason})
        form = refused.context["form"]
        assert "A ticket changed" in str(form.non_field_errors())
        assert form["reason"].value() == reason
        assert form["review"].value() == data["review"]
        assert b"Close as duplicate</button>" not in refused.content
    ticket.refresh_from_db()
    assert ticket.status == Status.OPEN


def test_workspace_revision_survives_lookup(client, pair):
    ticket, continuing = pair
    headers = {"X-VR-Ticket-Revision": "0"}
    start = client.get(action(ticket), headers=headers)
    assert start.context["form"].initial["expected_revision"] == 0
    refusal = client.post(
        action(ticket), {**start.context["form"].initial, "number": continuing.number}
    )
    assert services.STALE in refusal.context["form"].non_field_errors()
    assert continuing.subject.encode() not in refusal.content
    assert continuing.number.encode() not in refusal.content


def test_closure_refusal_preserves_the_review_and_reason(client, pair, agent):
    ticket, continuing = pair
    complaint = services.set_complaint(
        actor=agent,
        request=ticket,
        expected_revision=ticket.revision,
        is_complaint=True,
        reason="Client asked for a review.",
    )
    data = confirmation(client, complaint, continuing)
    response = client.post(action(complaint), data)
    form = response.context["form"]
    assert "supervisor" in str(form.non_field_errors())
    assert form["review"].value() == data["review"]
    assert form["reason"].value() == data["reason"]
    assert response.context["continuing"] == continuing
    complaint.refresh_from_db()
    assert complaint.status == Status.OPEN


def test_refusal_rereads_scope_after_wait(client, pair, monkeypatch):
    ticket, continuing = pair
    data = confirmation(client, ticket, continuing)

    def refuse(**kwargs):
        category = continuing.category
        category.is_restricted = True
        category.save()
        raise ValidationError("No longer available.")

    monkeypatch.setattr(services, "mark_duplicate", refuse)
    response = client.post(action(ticket), data)
    assert response.status_code == 404
    assert ticket.subject.encode() not in response.content
    assert continuing.subject.encode() not in response.content
    assert data["review"].encode() not in response.content
