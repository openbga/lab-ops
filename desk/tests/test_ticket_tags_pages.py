"""Staff-only setup, ticket dialog and list filters."""

import pytest
from django.urls import reverse

from clients.models import PortalAccess
from desk.models import Status
from desk.tagging import services
from desk.tagging.models import TicketTag, tags_for_ticket

from .test_contract import new_request, set_status

pytestmark = pytest.mark.django_db


@pytest.fixture
def manager(make_user):
    return make_user("manager", "admin")


def setup(page, tag=None):
    return reverse(f"ticket_tags:{page}", args=[tag.pk] if tag else [])


def action(ticket):
    return reverse("desk:request-tags", args=[ticket.pk])


def submit_data(client, ticket, *tags):
    form = client.get(action(ticket)).context["form"]
    return {
        **form.initial,
        "tags": [f"{tag.pk}:{tag.revision}" for tag in tags],
        "reason": "Review the route today.",
    }


def test_setup_filters_changes_and_history_require_admin(client, manager, agent, clinic_portal):
    client.force_login(manager)
    assert b"No ticket tags yet" in client.get(setup("list")).content
    response = client.post(setup("create"), {"name": "Route check"})
    tag = TicketTag.objects.get()
    assert response.url == setup("detail", tag)
    errors = client.post(setup("create"), {"name": "route check"})
    assert errors.context["form"].errors["name"]
    data = {"expected_revision": 1, "name": "  Delivery route  "}
    edit = setup("edit", tag)
    missing = client.post(edit, data).context["form"]
    assert missing.errors["reason"] and missing["name"].value() == data["name"]
    assert client.post(edit, {**data, "reason": "Use a clearer name."}).status_code == 302
    assert (
        client.post(setup("retire", tag), {"expected_revision": 1, "reason": "Stale."})
        .context["form"]
        .errors
    )
    assert (
        client.post(
            setup("retire", tag), {"expected_revision": 2, "reason": "Route closed."}
        ).status_code
        == 302
    )
    detail = client.get(setup("detail", tag))
    assert b"Use a clearer name." in detail.content and b"Route check" in detail.content
    assert b"Route closed." in detail.content and b"Delivery route" in detail.content
    assert client.get(edit).status_code == 404
    assert list(
        client.get(setup("list"), {"q": "route", "status": "retired"}).context["page_obj"]
    ) == [tag]
    assert not list(client.get(setup("list"), {"status": "active"}).context["page_obj"])
    for actor in (agent, clinic_portal):
        client.force_login(actor)
        for path in (
            setup("list"),
            setup("create"),
            setup("detail", tag),
            edit,
            setup("retire", tag),
        ):
            assert client.get(path).status_code == 403
        assert client.post(setup("create"), {"name": "Forged"}).status_code == 403


def test_edit_tags_preserves_drafts_and_list_context(client, manager, agent, category):
    ticket = new_request(agent, category)
    client.force_login(agent)
    assert b"No tags available" in client.get(action(ticket)).content
    tag = services.create(actor=manager, name="Courier route")
    data = submit_data(client, ticket, tag)
    assert (
        client.get(action(ticket), headers={"X-VR-Ticket-Revision": "0"})
        .context["form"]
        .initial["expected_revision"]
        == 0
    )
    missing = client.post(action(ticket), {**data, "reason": ""}).context["form"]
    assert missing.errors["reason"] and missing["tags"].value() == data["tags"]
    response = client.post(action(ticket), {**data, "list": "view=all"})
    assert response.url == reverse("desk:request-detail", args=[ticket.pk]) + "?list=view%3Dall"
    assert b"Courier route" in client.get(response.url).content
    assert b"This ticket changed" in client.post(action(ticket), data).content
    clear = submit_data(client, ticket)
    retired = services.retire(
        actor=manager, tag_id=tag.pk, expected_revision=1, reason="Queue closed."
    )
    assert client.post(action(ticket), clear).context["form"].errors["tags"]
    page = client.get(reverse("desk:request-list"), {"view": "all", "tag": tag.pk})
    assert list(page.context["page_obj"]) == [ticket]
    assert b"Courier route (retired)" in page.content
    assert client.post(action(ticket), submit_data(client, ticket)).status_code == 302
    forged = submit_data(client, ticket, retired)
    assert client.post(action(ticket), forged).context["form"].errors["tags"]
    assert not tags_for_ticket(ticket).exists()
    client.force_login(manager)
    history = client.get(reverse("desk:request-history", args=[ticket.pk]))
    assert b"Courier route" in history.content and b"Review the route today." in history.content


def test_ordinary_ticket_authorization_and_portal_omission(
    client, manager, agent, category, privacy_category, clinic, clinic_portal
):
    hidden = new_request(manager, privacy_category)
    ticket = new_request(agent, category, client=clinic)
    tag = services.create(actor=manager, name="Internal route follow-up")
    client.force_login(agent)
    assert client.get(action(hidden)).status_code == 404
    data = submit_data(client, ticket, tag)
    assert client.post(action(hidden), data).status_code == 404
    assert client.post(action(ticket), data).status_code == 302
    set_status(ticket, Status.CLOSED)
    detail = client.get(reverse("desk:request-detail", args=[ticket.pk]))
    assert action(ticket).encode() not in detail.content
    assert client.get(action(ticket)).status_code == 403
    PortalAccess.objects.create(user=clinic_portal, client=clinic, whole_organization=True)
    client.force_login(clinic_portal)
    for url in (
        reverse("portal:request-detail", args=[ticket.number]),
        reverse("portal:request-list"),
    ):
        page = client.get(url)
        assert page.status_code == 200
        assert b"Internal route follow-up" not in page.content
        assert b"Review the route today." not in page.content
        assert action(ticket).encode() not in page.content
    assert client.get(action(ticket)).status_code == 403
    assert client.post(action(ticket), data).status_code == 403
