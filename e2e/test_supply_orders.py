"""Organization-specific office supply orders from setup through fulfilment."""

import re
from dataclasses import dataclass
from pathlib import Path

import pytest
from conftest import demo_password
from django.urls import reverse
from helpers import field, make_user, native_select, pick, sign_in
from playwright.sync_api import expect

from accounts.models import User
from approvals.setup import save_step
from clients.models import ClientSite, PortalAccess
from clients.services import create_client, create_site
from desk.models import ServiceRequest
from request_forms import definition
from request_forms.models import CatalogItem, FieldKind, RequestTemplate
from request_forms.services import (
    correct_values,
    create_catalog,
    create_field,
    create_item,
    create_template,
    update_catalog,
)
from taxonomy.services import create_category

pytestmark = pytest.mark.django_db(transaction=True)
VIEWS = [
    pytest.param(width, theme, id=f"{width}-{theme}")
    for width in (360, 430, 1280)
    for theme in ("light", "dark")
]
SUBJECT = "Office envelope order by phone"
APPROVAL_NAME = "Check office order"
APPROVAL_REASON = "The example office confirmed the quantities."
PROGRESS_REASON = "The office team started preparing the envelopes."
FILLED_REASON = "All four envelopes were handed to the office desk."


@dataclass(frozen=True)
class Orders:
    password: str
    admin: User
    clerk: User
    alder: User
    birch: User
    site: ClientSite
    envelopes: RequestTemplate
    labels: RequestTemplate
    envelope: CatalogItem
    label: CatalogItem


@pytest.fixture
def orders():
    password = demo_password()
    admin = make_user("office_admin", password, "admin")
    clerk = make_user("office_clerk", password, "client_services")
    alder_client = create_client(actor=admin, name="Example Alder Office", account_number="ALDER")
    birch_client = create_client(actor=admin, name="Example Birch Office", account_number="BIRCH")
    alder = make_user("office_alder", password, client=alder_client)
    birch = make_user("office_birch", password, client=birch_client)
    PortalAccess.objects.create(user=alder, client=alder_client, whole_organization=True)
    site = create_site(actor=admin, client_id=alder_client.pk, name="Alder reception")
    group = create_category(actor=admin, key="office-services", name="Office services")
    category = create_category(
        actor=admin,
        key="office-orders",
        name="Office supplies",
        parent=group,
        client_may_raise=True,
    )

    def supply(key, catalog_name, name, item_name, **catalog_options):
        catalog = create_catalog(actor=admin, key=key, name=catalog_name, **catalog_options)
        item = create_item(actor=admin, catalog_id=catalog.pk, name=item_name)
        template = create_template(
            actor=admin, key=key, name=name, category=category, featured=True
        )
        create_field(
            actor=admin,
            template_id=template.pk,
            key="items",
            label="Items to order",
            kind=FieldKind.ITEMS,
            catalog=catalog,
            required=True,
        )
        return template, item

    envelopes, envelope = supply("envelopes", "Alder stationery", "Order envelopes", "A4 envelopes")
    labels, label = supply(
        "labels", "Birch stationery", "Order labels", "Address labels", clients=[birch_client.pk]
    )
    return Orders(password, admin, clerk, alder, birch, site, envelopes, labels, envelope, label)


@pytest.fixture
def display(page, request, width, theme):
    page.set_viewport_size({"width": width, "height": 860})
    page.emulate_media(color_scheme=theme)
    output = request.config.getoption("--screenshots-dir")

    def check(name, target):
        expect(target).to_be_visible()
        expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name
        if output:
            directory = Path(output)
            directory.mkdir(parents=True, exist_ok=True)
            target.scroll_into_view_if_needed()
            page.screenshot(path=directory / f"orders-{name}-{width}-{theme}.png")

    return check


def quantity(page, item):
    return page.get_by_role("textbox", name=item.name, exact=True)


def fact(page, label):
    return (
        page.locator("dl.vr-facts > div")
        .filter(has=page.locator("dt").get_by_text(label, exact=True))
        .locator("dd")
    )


def check_help(page, button, content):
    button.press("Enter")
    drawer = page.get_by_role("dialog", name="Page documentation")
    heading = drawer.get_by_role("heading", level=2)
    expect(heading).to_be_focused()
    expect(drawer).to_contain_text(content)
    heading.press("Escape")
    expect(drawer).to_be_hidden()
    expect(button).to_be_focused()


def sign_in_for(page, user, orders):
    page.context.clear_cookies()
    sign_in(page, user.username, orders.password)


@pytest.mark.parametrize(("width", "theme"), VIEWS)
def test_catalog_setup_controls_portal_offers(page, orders, display):
    sign_in_for(page, orders.admin, orders)
    page.goto(reverse("request_forms:catalog-detail", args=[orders.envelope.catalog_id]))
    offered = fact(page, "Named organizations")
    expect(offered).to_have_text("Every client organization")
    page.get_by_role("link", name="Edit catalog", exact=True).press("Enter")
    named = field(page, "Named organizations")
    pick(named, label=orders.alder.client.name)
    check_help(page, page.get_by_role("button", name="Help", exact=True), "Named organizations")
    expect(native_select(named)).to_have_values([str(orders.alder.client_id)])
    display("catalog-edit", page.get_by_role("group", name="Offered to", exact=True))
    field(page, "Reason for change").fill("This envelope selection belongs to the Alder office.")
    page.get_by_role("button", name="Save changes", exact=True).press("Enter")
    expect(offered).to_have_text(orders.alder.client.name)
    display("catalog-audience", offered)

    envelope_url = reverse("portal_forms:raise", args=[orders.envelopes.key])
    for user, allowed, unavailable, item, hidden in (
        (orders.birch, orders.labels, orders.envelopes, orders.label, orders.envelope),
        (orders.alder, orders.envelopes, orders.labels, orders.envelope, orders.label),
    ):
        sign_in_for(page, user, orders)
        menu = page.locator(".vr-service-menu")
        expect(menu.get_by_role("link", name=allowed.portal_label)).to_be_visible()
        expect(menu.get_by_role("link", name=unavailable.portal_label)).to_have_count(0)
        page.goto(reverse("portal_forms:choose"))
        expect(menu.get_by_role("link", name=unavailable.portal_label)).to_have_count(0)
        menu.get_by_role("link", name=allowed.portal_label).press("Enter")
        expect(page.get_by_role("heading", level=1, name=allowed.portal_label)).to_be_visible()
        expect(quantity(page, item)).to_be_visible()
        expect(page.get_by_text(hidden.name, exact=True)).to_have_count(0)
        if user == orders.birch:
            assert page.goto(envelope_url).status == 404

    display("portal-raise", quantity(page, orders.envelope))
    quantity(page, orders.envelope).fill("2")
    page.get_by_role("button", name="Send ticket", exact=True).press("Enter")
    expect(page.get_by_text(re.compile(r"Ticket REQ-\d{6} sent"))).to_be_visible()
    expect(fact(page, "Fulfilment")).to_have_text("Requested")
    raised = ServiceRequest.objects.get(filled_form__template=orders.envelopes)
    assert raised.client_id == orders.alder.client_id
    assert raised.filled_form.values.get(key="items").value[0]["quantity"] == 2


@pytest.mark.parametrize(("width", "theme"), VIEWS)
def test_staff_refreshes_the_ticket_form_and_fills_the_order(page, orders, display):
    catalog = orders.envelope.catalog
    update_catalog(
        actor=orders.admin,
        catalog_id=catalog.pk,
        expected_revision=catalog.revision,
        reason="Offer the envelopes to the Alder office.",
        clients=[orders.alder.client_id],
    )
    orders.envelopes.refresh_from_db()
    save_step(
        actor=orders.admin,
        template_id=orders.envelopes.pk,
        expected_revision=orders.envelopes.revision,
        key="check-office-order",
        name=APPROVAL_NAME,
        instructions="Check the quantities for this office.",
        position=1,
        people=[orders.clerk],
    )
    sign_in_for(page, orders.clerk, orders)
    page.goto(reverse("desk:request-create"))
    pick(field(page, "Category"), label=orders.envelopes.category.name)
    terms = page.locator("[name=category_terms]")
    expect(terms).to_have_count(1)
    section = page.locator("#category-section")
    expect(section).not_to_contain_text(orders.envelopes.name)
    expect(section).not_to_contain_text(orders.labels.name)
    expect(quantity(page, orders.envelope)).to_have_count(0)

    pick(field(page, "Organization"), label=orders.alder.client.name)
    picker = native_select(field(page, "Ticket form"))
    expect(picker.locator("option")).to_have_text(
        ["No form", f"{orders.envelopes.name} (selected organizations only)"]
    )
    amount = quantity(page, orders.envelope)
    amount.fill("4")
    field(page, "Subject").fill(SUBJECT)
    body = "The office coordinator asked for four envelopes."
    field(page, "What the client asked").fill(body)
    previous_terms = terms.element_handle()
    pick(field(page, "Site"), label=f"{orders.site.name} · {orders.alder.client.name}")
    page.wait_for_function("(previous) => !previous.isConnected", arg=previous_terms)
    expect(amount).to_have_value("4")
    expect(field(page, "Subject")).to_have_value(SUBJECT)
    expect(field(page, "What the client asked")).to_have_value(body)
    display("staff-intake", amount)
    page.get_by_role("button", name="Log ticket", exact=True).press("Enter")
    expect(page.get_by_text(re.compile(r"Ticket REQ-\d{6} logged"))).to_be_visible()
    ticket = ServiceRequest.objects.get(subject=SUBJECT)
    assert ticket.client_id == orders.alder.client_id
    assert ticket.site_id == orders.site.pk
    assert ticket.filled_form.values.get(key="items").value[0]["quantity"] == 4
    initial_status = ticket.status

    status = fact(page, "Fulfilment")
    expect(status).to_contain_text("Requested")
    update = status.get_by_role("link", name="Update fulfilment", exact=True)
    update.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    choice = field(dialog, "Fulfilment action")
    reason = field(dialog, "Reason")
    submit = dialog.get_by_role("button", name="Update fulfilment", exact=True)
    expect(dialog.get_by_text("Approval required", exact=True)).to_be_visible()
    expect(native_select(choice).locator("option[value=filled]")).to_have_count(0)
    expect(native_select(choice).locator("option[value=partly_filled]")).to_have_count(0)
    check_help(page, dialog.locator("[data-vr-documentation-toggle]"), "Update fulfilment")
    display("approval-required", dialog)
    pick(choice, "in_progress")
    submit.press("Enter")
    expect(reason).to_be_focused()
    expect(native_select(choice)).to_have_value("in_progress")
    reason.fill(PROGRESS_REASON)
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    expect(status).to_contain_text("In progress")

    approvals = page.locator("section[aria-labelledby=approvals-heading]")
    approvals.get_by_role("link", name="Record approval decision").press("Enter")
    dialog.get_by_role("radio", name="Approved with changes", exact=True).check()
    field(dialog, "Reason").fill(APPROVAL_REASON)
    dialog.get_by_role("button", name="Record approval decision", exact=True).press("Enter")
    expect(approvals).to_contain_text("Approved with changes")
    update.press("Enter")
    pick(choice, "supply")
    field(dialog, "Items to order · A4 envelopes").fill("4")
    reason.fill(FILLED_REASON)
    display("fill-order", dialog)
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    expect(status).to_contain_text("Filled")
    expect(page.get_by_text("Fulfilment changed from In progress to Filled")).to_be_visible()
    display("staff-filled", status)
    ticket.refresh_from_db()
    assert ticket.status == initial_status
    assert ticket.fulfilment_changes.get(status="filled").reason == FILLED_REASON

    sign_in_for(page, orders.alder, orders)
    page.goto(reverse("portal:request-detail", args=[ticket.number]))
    expect(status).to_have_text("Filled")
    expect(page.get_by_role("main")).to_contain_text(orders.envelope.name)
    expect(page.get_by_role("link", name="Update fulfilment", exact=True)).to_have_count(0)
    for private in (APPROVAL_NAME, APPROVAL_REASON, PROGRESS_REASON, FILLED_REASON):
        expect(page.get_by_role("main")).not_to_contain_text(private)
    display("portal-filled", status)


@pytest.mark.parametrize(("width", "theme"), VIEWS)
def test_partial_supply_shows_only_the_remaining_items_due(page, orders, display):
    catalog_id = orders.envelope.catalog_id
    storage = create_item(
        actor=orders.admin, catalog_id=catalog_id, name="Storage boxes", unit="box"
    )
    parcel = create_item(
        actor=orders.admin, catalog_id=catalog_id, name="Parcel labels", unit="roll"
    )
    sign_in_for(page, orders.alder, orders)
    page.goto(reverse("portal_forms:raise", args=[orders.envelopes.key]))
    page.get_by_role("textbox", name="Storage boxes").fill("10")
    page.get_by_role("textbox", name="Parcel labels").fill("4")
    page.get_by_role("button", name="Send ticket", exact=True).press("Enter")
    status = fact(page, "Fulfilment")
    expect(status).to_have_text("Requested")
    ticket = ServiceRequest.objects.get(filled_form__template=orders.envelopes)
    url = reverse("desk:request-detail", args=[ticket.pk])
    sign_in_for(page, orders.clerk, orders)
    page.goto(url)
    update = status.get_by_role("link", name="Update fulfilment")
    update.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    choice = field(dialog, "Fulfilment action")
    boxes = field(dialog, "Items to order · Storage boxes")
    labels = field(dialog, "Items to order · Parcel labels")
    reason = field(dialog, "Reason")
    submit = dialog.get_by_role("button", name="Update fulfilment")
    pick(choice, "supply")
    boxes.fill("6")
    labels.fill("4")
    reason.fill("Reception collected the labels and six boxes.")
    display("issue", dialog)
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    expect(status).to_contain_text("Partly filled")
    table = page.get_by_role("table", name="Order quantities")
    boxes_row = table.get_by_role("row").filter(has_text="Storage boxes")
    labels_row = table.get_by_role("row").filter(has_text="Parcel labels")
    expect(boxes_row.locator("td")).to_have_text(["10", "6", "4"])
    expect(labels_row.locator("td")).to_have_text(["4", "4", "0"])
    display("staff-partial", table)
    update.press("Enter")
    pick(choice, "supply")
    boxes.fill("5")
    reason.fill("Reception collected the rest.")
    submit.press("Enter")
    expect(boxes).to_be_focused()
    expect(boxes).to_have_value("5")
    expect(reason).to_have_value("Reception collected the rest.")
    expect(dialog).to_contain_text("Only 4 remaining")
    display("overfill", dialog)
    sign_in_for(page, orders.alder, orders)
    page.goto(reverse("portal:request-detail", args=[ticket.number]))
    expect(status).to_have_text("Partly filled")
    expect(boxes_row.locator("td")).to_have_text(["10", "6", "4"])
    expect(labels_row.locator("td")).to_have_text(["4", "4", "0"])
    expect(page.get_by_role("main")).not_to_contain_text("Reception collected")
    display("portal-partial", table)
    sign_in_for(page, orders.clerk, orders)
    page.goto(url)
    update.press("Enter")
    pick(choice, "supply")
    boxes.fill("4")
    reason.fill("Reception collected the rest.")
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    expect(status).to_contain_text("Filled")
    expect(boxes_row.locator("td")).to_have_text(["10", "10", "0"])

    correct_values(
        actor=orders.clerk,
        request=ticket,
        expected_definition=definition.token(orders.envelopes),
        expected={"items": ticket.filled_form.values.get(key="items").pk},
        values={"items": {storage.pk: 9, parcel.pk: 8}},
        reason="Reception clarified the order after collecting the supplies.",
    )
    page.reload()
    expect(status).to_contain_text("Requested")
    expect(boxes_row.locator("td")).to_have_text(["9", "10", "0"])
    expect(labels_row.locator("td")).to_have_text(["8", "4", "4"])
    message = "Earlier supplies exceed the corrected request by 1."
    expect(boxes_row).to_contain_text(message)
    assert boxes_row.locator("th").evaluate("cell => cell.scrollWidth <= cell.clientWidth")
    display("staff-excess", table)
    update.press("Enter")
    expect(dialog).to_contain_text(message)
    pick(choice, "supply")
    labels.fill("4")
    dialog.get_by_role("checkbox", name="I checked earlier supplies").check()
    reason.fill("Reception collected the remaining labels.")
    display("review-excess", dialog)
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    expect(status).to_contain_text("Filled")
    sign_in_for(page, orders.alder, orders)
    page.goto(reverse("portal:request-detail", args=[ticket.number]))
    expect(status).to_have_text("Filled")
    expect(boxes_row).to_contain_text(message)
    assert boxes_row.locator("th").evaluate("cell => cell.scrollWidth <= cell.clientWidth")
    expect(boxes_row.locator("td")).to_have_text(["9", "10", "0"])
    expect(labels_row.locator("td")).to_have_text(["8", "8", "0"])
    display("portal-excess", table)


@pytest.mark.parametrize(
    ("width", "theme"),
    [(390, "light"), (390, "dark"), (1280, "light"), (1280, "dark")],
)
def test_lead_counts_stock_before_order_and_recounts(page, orders, display):
    from teams.models import TeamMembership, ensure_default_team

    team = ensure_default_team()
    TeamMembership.objects.create(team=team, user=orders.clerk, is_lead=True)
    boxes = create_item(
        actor=orders.admin, catalog_id=orders.envelope.catalog_id, name="Storage boxes", unit="box"
    )
    team_url = reverse("teams:team-detail", args=[team.pk])
    stock_url = reverse("teams:supply-stock-item", args=[team.pk, boxes.pk])
    sign_in_for(page, orders.clerk, orders)
    page.goto(team_url)
    page.get_by_role("link", name="Supply stock", exact=True).press("Enter")
    display("stock-list", page.get_by_role("table"))
    page.get_by_role("link", name=boxes.name, exact=True).press("Enter")
    expect(page).to_have_url(re.compile(re.escape(stock_url) + "$"))
    display("stock-uncounted", page.get_by_role("region", name="Record count"))
    count = field(page, "Count")
    minimum = field(page, "Minimum")
    submit = page.get_by_role("button", name="Record count", exact=True)
    count.fill("-1")
    minimum.fill("4")
    submit.press("Enter")
    expect(count).to_be_focused()
    expect(count).to_have_value("-1")
    expect(minimum).to_have_value("4")
    count.fill("3")
    submit.press("Enter")
    scope = page.get_by_role("main")
    expect(scope).to_contain_text("Low stock")
    check_help(page, page.locator("[data-vr-documentation-toggle]").first, "Correction reason")

    sign_in_for(page, orders.alder, orders)
    page.goto(reverse("portal_forms:raise", args=[orders.envelopes.key]))
    page.get_by_role("textbox", name=boxes.name).fill("10")
    page.get_by_role("button", name="Send ticket", exact=True).press("Enter")
    table = page.get_by_role("table", name="Order quantities")
    expect(table.get_by_text(boxes.name, exact=False)).to_be_visible()
    expect(table).not_to_contain_text("Low stock")
    expect(table).not_to_contain_text("3 box")
    display("stock-portal-order", table)

    ticket = ServiceRequest.objects.get(filled_form__template=orders.envelopes)
    ticket_url = reverse("desk:request-detail", args=[ticket.pk])
    sign_in_for(page, orders.clerk, orders)
    page.goto(ticket_url)
    row = table.get_by_role("row").filter(has_text=boxes.name)
    expect(row).to_contain_text("3 box")
    expect(row).to_contain_text("Low stock")
    display("stock-order-low", row)
    row.get_by_role("link", name="Manage stock", exact=False).press("Enter")
    count.fill("6")
    submit.press("Enter")
    history = page.get_by_role("region", name="Count history")
    expect(history).to_contain_text("3 box")
    expect(history).to_contain_text("6 box")
    expect(scope).not_to_contain_text("Low stock")
    display("stock-count-history", history)
    page.goto(ticket_url)
    expect(row).to_contain_text("6 box")
    expect(row).not_to_contain_text("Low stock")
