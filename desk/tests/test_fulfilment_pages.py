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


def submission(client, ticket, *, supply=None, **overrides):
    form = client.get(action(ticket)).context["form"]
    if supply is not None:
        overrides.update({"status": "supply", form.state.lines[0].input_name: supply})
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
    data = submission(client, order, supply=1)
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
    assert client.post(action(order), submission(client, order, supply=2)).status_code == 302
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


def test_rejected_supply_keeps_input_refuses_duplicates_unknown_and_stale_lines(client, order):
    form = client.get(action(order)).context["form"]
    line = form.state.lines[0]
    data = {**form.initial, "status": "supply", "reason": REASON}
    for bad in ("3", "-1", "1.2", "1e0", ["1", "2"]):
        refused = client.post(action(order), {**data, line.input_name: bad})
        assert refused.context["form"].errors
        assert REASON in main(refused)
    for extra in ({"quantity_999_999": "1"}, {"status": "filled"}, {"status": "in_progress"}):
        refused = client.post(action(order), {**data, line.input_name: "1", **extra})
        assert refused.context["form"].errors
    assert not order.fulfilment_changes.exists()
    data[line.input_name] = "1"
    assert client.post(action(order), data).status_code == 302
    stale = client.post(action(order), data)
    assert "Unsaved update" in main(stale) and "readonly" in main(stale)
    assert stale.context["form"][line.input_name].value() == "1"
    assert order.fulfilment_changes.get().lines.get().supplied == 1


def test_portal_export_and_supervisor_history_share_only_eligible_quantities(
    client, order, agent, clinic_portal, make_user, stationery
):
    assert client.post(action(order), submission(client, order, supply=1)).status_code == 302
    field = stationery.fields.get()
    line = client.get(action(order)).context["form"].state.lines[0]
    data = submission(client, order, status="correct", **{line.input_name: "2"})
    assert client.post(action(order), data).status_code == 302
    order.refresh_from_db()
    lead = make_user("office_supervisor", "supervisor")
    client.force_login(lead)
    history_url = reverse("desk:request-history", args=[order.pk])
    history = main(client.get(history_url))
    assert "Correct supplied totals · Paper goods · Envelopes" in history
    assert '<del class="vr-prior">1</del>' in history and REASON in history
    export_url = reverse("desk:request-export", args=[order.pk])
    export = {"expected_revision": order.revision, "format": "html"}
    printable = b"".join(client.post(export_url, export).streaming_content)
    assert b"Order quantities" in printable and b"Correct supplied totals" in printable
    assert REASON.encode() not in printable
    client.force_login(clinic_portal)
    page = main(client.get(portal(order)))
    assert "Order quantities" in page and "Remaining" in page and "Filled" in page
    assert REASON not in page and "Correct supplied totals" not in page
    for changes in (
        {"holds_patient_information": True},
        {"holds_patient_information": False, "audience": Audience.STAFF},
    ):
        stationery.fields.filter(pk=field.pk).update(**changes)
        client.force_login(clinic_portal)
        assert "Order quantities" not in main(client.get(portal(order)))
        client.force_login(agent)
        assert "Order quantities" not in main(client.get(detail(order)))
        client.force_login(lead)
        history = main(client.get(history_url))
        assert "Correct supplied totals" not in history and "Envelopes" not in history
        printable = b"".join(client.post(export_url, export).streaming_content)
        assert b"Order quantities" not in printable and b"Correct supplied totals" not in printable


def test_corrected_order_retains_visible_supplies_and_requires_explicit_review(
    client, order, agent, stationery
):
    data = submission(client, order, supply=1)
    assert client.post(action(order), data).status_code == 302
    item = stationery.fields.get().catalog.items.get()
    correct_values(
        actor=agent,
        request=order,
        values={"items": {item.pk: 3}},
        expected={"items": current(order)["items"].pk},
        expected_definition=definition.token(stationery),
        reason="One more envelope.",
    )
    page = client.get(action(order))
    assert "Requested 3. Supplied 1. Remaining 2." in main(page)
    data = submission(client, order, supply=2)
    refused = client.post(action(order), data)
    assert "reviewed" in refused.context["form"].errors
    assert order.fulfilment_changes.count() == 1
    assert client.post(action(order), {**data, "reviewed": "on"}).status_code == 302
    assert order.fulfilment_changes.get(status="filled").lines.get().supplied == 3


def test_reduction_explains_prior_excess_and_allows_filling_the_other_item(
    client, order, agent, stationery, clinic_portal
):
    assert client.post(action(order), submission(client, order, supply=2)).status_code == 302
    catalog = stationery.fields.get().catalog
    envelopes = catalog.items.get()
    labels = catalog.items.create(name="Labels", unit="roll")
    correct_values(
        actor=agent,
        request=order,
        values={"items": {envelopes.pk: 1, labels.pk: 4}},
        expected={"items": current(order)["items"].pk},
        expected_definition=definition.token(stationery),
        reason="One envelope and four label rolls.",
    )
    message = "Earlier supplies exceed the corrected request by 1."
    page = client.get(action(order))
    assert message in main(page) and "Leave this item blank" in main(page)
    assert message in main(client.get(detail(order)))
    label_line = next(
        line for line in page.context["form"].state.lines if line.item_id == labels.pk
    )
    data = submission(client, order, status="supply", reviewed="on", **{label_line.input_name: "4"})
    assert client.post(action(order), data).status_code == 302
    staff = main(client.get(detail(order)))
    assert message in staff and "Filled" in staff
    order.refresh_from_db()
    export = client.post(
        reverse("desk:request-export", args=[order.pk]),
        {"expected_revision": order.revision, "format": "html"},
    )
    assert message.encode() in b"".join(export.streaming_content)
    client.force_login(clinic_portal)
    status = main(client.get(portal(order)))
    assert message in status and "Filled" in status
