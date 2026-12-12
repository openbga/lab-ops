"""The same whole-order status on ordinary staff records and the scoped client page."""

import pytest
from django.urls import reverse

from approvals.models import Step
from desk.models import Status
from request_forms import definition
from request_forms.models import Audience, Catalog, FieldKind, RequestTemplate
from request_forms.services import correct_values
from request_forms.tests.test_values import current, portal_raise
from teams.models import TeamPolicy

from .test_contract import set_status
from .test_portal import main

pytestmark = pytest.mark.django_db

REASON = "Desk stationery checked by the office team."


@pytest.fixture
def stationery(category):
    catalog = Catalog.objects.create(key="stationery", name="Stationery")
    catalog.items.create(name="Envelopes")
    template = RequestTemplate.objects.create(
        key="office", name="Office order", category=category, offered_in_portal=True
    )
    template.fields.create(key="items", label="Paper goods", kind=FieldKind.ITEMS, catalog=catalog)
    return template


@pytest.fixture
def order(stationery, clinic_portal, agent, client):
    client.force_login(agent)
    item = stationery.fields.get().catalog.items.get()
    return portal_raise(clinic_portal, stationery, {"items": {item.pk: 2}})


def action(ticket):
    return reverse("desk:request-fulfilment", args=[ticket.pk])


def detail(ticket):
    return reverse("desk:request-detail", args=[ticket.pk])


def portal(ticket):
    return reverse("portal:request-detail", args=[ticket.number])


def submission(client, ticket, **overrides):
    form = client.get(action(ticket)).context["form"]
    return {**form.initial, "status": "in_progress", "reason": REASON, **overrides}


def test_ticket_dialog_and_fallback_preserve_queue_and_revision(client, order):
    for headers in ({}, {"X-VR-Ticket-Pane": "1"}):
        page = client.get(detail(order), {"list": "view=all"}, headers=headers)
        assert "Requested" in main(page)
        token = page.context["fulfilment"].token
        assert f"{action(order)}?order={token}&amp;list=view%3Dall" in main(page)
    response = client.get(
        action(order),
        {"list": "view=all", "order": token},
        headers={"X-VR-Ticket-Revision": str(order.revision)},
    )
    assert response.context["cancel_url"] == detail(order) + "?list=view%3Dall"
    assert b"Update fulfilment" in response.content
    assert b"Only staff can see the reason" in response.content
    assert b'name="order_token"' in response.content
    assert "no-store" in response["Cache-Control"]
    data = {**response.context["form"].initial, "list": "view=all", "status": "in_progress"}
    refused = client.post(action(order), data)
    assert "reason" in refused.context["form"].errors
    assert refused.context["form"]["status"].value() == "in_progress"
    assert not order.fulfilment_changes.exists()
    saved = client.post(action(order), {**data, "reason": REASON})
    assert saved.url == response.context["cancel_url"]
    stale = client.post(action(order), {**data, "reason": REASON, "status": "filled"})
    assert stale.context["form"].non_field_errors()
    assert REASON.encode() in stale.content
    assert order.fulfilment_changes.get().status == "in_progress"


def test_current_status_in_print_history_and_portal(client, order, clinic_portal, make_user):
    data = submission(client, order, status="partly_filled")
    assert client.post(action(order), data).status_code == 302
    order.refresh_from_db()
    page = client.get(detail(order))
    assert "Partly filled" in main(page)
    assert "Partly filled" in main(page).split('id="conversation-heading"')[-1]
    report = client.post(
        reverse("desk:request-export", args=[order.pk]),
        {"expected_revision": order.revision, "format": "html"},
    )
    facts = b"".join(report.streaming_content).split(b'<h2 id="conversation"')[0]
    assert b"Fulfilment" in facts and b"Partly filled" in facts
    client.force_login(make_user("lead", "supervisor"))
    history = client.get(reverse("desk:request-history", args=[order.pk]))
    assert REASON.encode() in history.content and b"Partly filled" in history.content
    client.force_login(clinic_portal)
    page = client.get(portal(order))
    assert "Fulfilment" in main(page) and "Partly filled" in main(page)
    for private in (REASON, data["order_token"], "Update fulfilment", "Approval required"):
        assert private not in main(page)
    assert client.get(action(order)).status_code == 403
    assert client.post(action(order), data).status_code == 403
    client.force_login(make_user("peer", client=clinic_portal.client))
    assert client.get(portal(order)).status_code == 404


@pytest.fixture
def awaiting_review(stationery, agent, clinic_portal):
    check = Step.objects.create(
        template=stationery, position=1, key="office", name="Office review", instructions="Review."
    )
    check.people.add(agent)
    item = stationery.fields.get().catalog.items.get()
    return portal_raise(clinic_portal, stationery, {"items": {item.pk: 1}})


def test_assignment_alone_never_grants_fulfilment(client, awaiting_review, agent):
    TeamPolicy.objects.create(is_enabled=True)
    client.force_login(agent)
    for headers in ({}, {"X-VR-Ticket-Pane": "1"}):
        page = main(client.get(detail(awaiting_review), headers=headers))
        assert "Assigned work" in page
        assert "Fulfilment" not in page and action(awaiting_review) not in page
    assert client.get(action(awaiting_review)).status_code == 404
    assert client.post(action(awaiting_review), {"status": "in_progress"}).status_code == 404


def test_approval_notice_and_choices(client, awaiting_review, agent):
    ticket = awaiting_review
    client.force_login(agent)
    page = client.get(action(ticket))
    assert "Approval required" in main(page)
    assert 'value="filled"' not in main(page)
    assert 'value="partly_filled"' not in main(page)
    assert 'value="in_progress"' in main(page)
    data = {**page.context["form"].initial, "status": "filled", "reason": REASON}
    refused = client.post(action(ticket), data)
    assert "status" in refused.context["form"].errors
    assert REASON.encode() in refused.content and not ticket.fulfilment_changes.exists()


def test_order_change_resets_client_status_and_prompts_staff(
    client, order, agent, stationery, clinic_portal
):
    assert client.post(action(order), submission(client, order, status="filled")).status_code == 302
    item = stationery.fields.get().catalog.items.get()
    correct_values(
        actor=agent,
        request=order,
        values={"items": {item.pk: 3}},
        expected={"items": current(order)["items"].pk},
        expected_definition=definition.token(stationery),
        reason="One more envelope.",
    )
    page = client.get(detail(order))
    assert "Review fulfilment" in main(page) and "Requested" in main(page)
    assert "Review fulfilment" in main(client.get(action(order)))
    client.force_login(clinic_portal)
    page = client.get(portal(order))
    assert "Requested" in main(page)
    assert "Review fulfilment" not in main(page) and "Filled" not in main(page)


def test_outdated_order_link_and_ineligible_order(client, order, stationery, clinic_portal):
    page = client.get(action(order), {"order": "outdated"})
    assert "Order changed" in main(page)
    data = {**page.context["form"].initial, "reason": REASON, "status": "filled"}
    refused = client.post(action(order), data)
    assert b"review the current items" in refused.content
    assert not order.fulfilment_changes.exists()
    stationery.fields.update(audience=Audience.STAFF)
    assert "Fulfilment" not in main(client.get(detail(order)))
    assert client.get(action(order)).status_code == 404
    assert client.post(action(order), data).status_code == 404
    client.force_login(clinic_portal)
    assert "Fulfilment" not in main(client.get(portal(order)))


def test_closed_ticket_is_read_only(client, order):
    data = submission(client, order)
    set_status(order, Status.CLOSED)
    page = client.get(detail(order))
    assert "Requested" in main(page) and "Update fulfilment" not in main(page)
    assert client.get(action(order)).status_code == 403
    assert client.post(action(order), data).status_code == 403
    assert not order.fulfilment_changes.exists()


def test_last_item_removed_preserves_unsaved_reason(client, order, agent, stationery):
    data = submission(client, order)
    correct_values(
        actor=agent,
        request=order,
        values={"items": {}},
        expected={"items": current(order)["items"].pk},
        expected_definition=definition.token(stationery),
        reason="No envelopes needed.",
    )
    page = main(client.post(action(order), data))
    assert REASON in page and "Unsaved update" in page and "readonly" in page
    assert "review the current items" in page
    assert client.get(action(order)).status_code == 404
    assert not order.fulfilment_changes.exists()
