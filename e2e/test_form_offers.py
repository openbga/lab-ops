"""An administrator sets a ticket form's audience, which the portal and desk use on intake."""

import re
from pathlib import Path

import pytest
from django.urls import reverse
from helpers import field, make_user, native_select, pick, sign_in
from playwright.sync_api import Page, expect

from clients.models import OrganizationType

DESKTOP = {"width": 1280, "height": 800}
PHONE = {"width": 360, "height": 780}
WIDE_PHONE = {"width": 430, "height": 900}
CONSULTING = OrganizationType.CONSULTING.label
FORM_NAME = "Sampling appointment"
FORM_FIELD = "Preferred appointment window"
INSTRUCTIONS = "Suggest when the sampling point will be accessible."
GENERAL_FORM = "General sampling question"
RESTRICTED_LABEL = f"{FORM_NAME} (selected organizations only)"

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.parametrize(
        ("viewport", "theme"),
        [(DESKTOP, "light"), (PHONE, "dark")],
        ids=["desktop-light", "phone-dark"],
    ),
]


@pytest.fixture
def display(page, viewport, theme, request):
    page.set_viewport_size(viewport)
    page.emulate_media(color_scheme=theme)
    output = request.config.getoption("--screenshots-dir")

    def check(stage, target):
        expect(target).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), stage
        if output and viewport == DESKTOP:
            directory = Path(output)
            directory.mkdir(parents=True, exist_ok=True)
            for size in (PHONE, WIDE_PHONE, DESKTOP):
                page.set_viewport_size(size)
                for scheme in ("light", "dark"):
                    page.emulate_media(color_scheme=scheme)
                    target.scroll_into_view_if_needed()
                    assert page.evaluate(
                        "document.documentElement.scrollWidth <= window.innerWidth"
                    ), (stage, size, scheme)
                    page.screenshot(path=directory / f"offer-{stage}-{size['width']}-{scheme}.png")
            page.set_viewport_size(viewport)
            page.emulate_media(color_scheme=theme)

    return check


@pytest.fixture
def offer(demo):
    from accounts.models import User
    from clients.models import Client
    from clients.services import create_client
    from request_forms.models import FieldKind
    from request_forms.services import create_field, create_template
    from taxonomy.models import RequestCategory
    from taxonomy.services import create_category

    admin = User.objects.get(username="demo_admin")
    consulting = create_client(
        actor=admin,
        name="Example Field Engineering",
        account_number="EXFIELD",
        organization_type=OrganizationType.CONSULTING,
        country="US",
    )
    make_user("e2e_field_engineering", demo.password, client=consulting)
    water = Client.objects.get(account_number="EXWATER")
    category = create_category(
        actor=admin,
        key="e2e-sampling-appointment",
        name="Sampling appointments",
        parent=RequestCategory.objects.get(key="supplies-logistics"),
        client_may_raise=True,
    )
    create_template(actor=admin, key="e2e-general-sampling", name=GENERAL_FORM, category=category)
    template = create_template(
        actor=admin,
        key="e2e-sampling-appointment",
        name=FORM_NAME,
        category=category,
        instructions=INSTRUCTIONS,
        featured=True,
        clients=[water.pk],
        organization_types=[OrganizationType.CONSULTING],
    )
    create_field(
        actor=admin,
        template_id=template.pk,
        key="appointment-window",
        label=FORM_FIELD,
        kind=FieldKind.SHORT_TEXT,
        required=True,
    )
    return template, consulting


def test_admin_creates_and_edits_the_offer(page: Page, demo, viewport, display):
    from clients.models import Client
    from request_forms.models import RequestTemplate

    name = "Set up a sampling appointment"
    water = Client.objects.get(account_number="EXWATER")
    sign_in(page, "demo_admin", demo.password)
    if viewport == PHONE:
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu"
        ).click()
    page.locator("#vr-nav").get_by_role("link", name="Ticket forms", exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1, name="Ticket forms")).to_be_visible()
    page.get_by_role("link", name="New ticket form", exact=True).first.press("Enter")

    field(page, "Form name").fill(name)
    pick(field(page, "Category"), label="Supplies and logistics: Bottle kit order")
    audience = page.get_by_role("group", name="Offered to", exact=True)
    types = audience.get_by_role("combobox", name="Organization types", exact=True)
    types.focus()
    types.press_sequentially("Engineering")
    choice = page.get_by_role("option", name=CONSULTING, exact=True)
    expect(choice).to_be_visible()
    types.press("Enter")
    expect(native_select(types)).to_have_values([OrganizationType.CONSULTING.value])

    named = field(audience, "Named organizations")
    pick(named, label=water.name)
    help_button = page.get_by_role("button", name="Help", exact=True)
    help_button.press("Enter")
    help_panel = page.locator("#vr-documentation")
    expect(help_panel.get_by_text("Choose which organizations can use the form")).to_be_visible()
    help_panel.get_by_role("heading", level=2).press("Escape")
    expect(help_panel).to_be_hidden()
    expect(help_button).to_be_focused()
    expect(native_select(named)).to_have_values([str(water.pk)])
    display("create", audience)

    page.get_by_role("button", name="Create ticket form", exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1, name=name)).to_be_visible()
    audience_detail = page.locator("dl > div").filter(
        has=page.get_by_text("Offered to", exact=True)
    )
    expect(audience_detail).to_contain_text(CONSULTING)
    expect(audience_detail).to_contain_text(water.name)
    display("details", audience_detail)

    page.get_by_role("link", name="Edit form", exact=True).press("Enter")
    expect(native_select(types)).to_have_values([OrganizationType.CONSULTING.value])
    expect(native_select(named)).to_have_values([str(water.pk)])
    display("edit", audience)
    types.press("Backspace")
    expect(native_select(types)).to_have_values([])
    field(page, "Reason for change").fill("Keep this form for the example water authority.")
    page.get_by_role("button", name="Save changes", exact=True).press("Enter")
    expect(page.get_by_text("Changes recorded with their reason.")).to_be_visible()
    expect(audience_detail).to_contain_text(water.name)
    expect(audience_detail).not_to_contain_text(CONSULTING)
    saved = RequestTemplate.objects.get(name=name)
    assert saved.organization_types == []
    assert list(saved.clients.all()) == [water]


def test_portal_menu_and_request_again_follow_the_current_offer(page: Page, demo, offer, display):
    from accounts.models import User
    from clients.services import update_client
    from desk.models import ServiceRequest

    template, consulting = offer
    form_url = reverse("portal_forms:raise", args=[template.key])
    chooser = reverse("portal_forms:choose")
    tile = page.locator(".vr-service-menu").get_by_role("link", name=re.compile(rf"^{FORM_NAME}\b"))

    # The named utility gets the form even though its type is not on the offer.
    sign_in(page, "demo_client_water", demo.password)
    expect(tile).to_have_count(1)
    assert page.goto(form_url).status == 200
    page.context.clear_cookies()

    # The clinic is neither listed nor of the selected type.
    sign_in(page, "demo_client", demo.password)
    expect(page.get_by_role("heading", name="How can we help?")).to_be_visible()
    expect(tile).to_have_count(0)
    page.get_by_role("link", name="New ticket").first.press("Enter")
    expect(page).to_have_url(re.compile(f"{chooser}$"))
    expect(tile).to_have_count(0)
    assert page.goto(form_url).status == 404
    page.context.clear_cookies()

    # The unlisted consulting firm gets the form by type and raises a ticket with it.
    sign_in(page, "e2e_field_engineering", demo.password)
    expect(tile).to_have_count(1)
    display("portal-menu", tile)
    tile.press("Enter")
    expect(page.get_by_role("heading", level=1, name=FORM_NAME)).to_be_visible()
    expect(page.get_by_role("combobox", name="Organization", exact=True)).to_have_count(0)
    field(page, FORM_FIELD).fill("Weekday mornings")
    page.get_by_role("button", name="Send ticket", exact=True).press("Enter")
    expect(page.get_by_text(re.compile(r"Ticket REQ-\d{6} sent"))).to_be_visible()
    created = ServiceRequest.objects.get(filled_form__template=template)
    assert created.client_id == consulting.pk
    ticket_url = page.url
    repeat = page.get_by_role("link", name="Request again", exact=True)
    repeat.press("Enter")
    expect(field(page, FORM_FIELD)).to_have_value("Weekday mornings")

    update_client(
        actor=User.objects.get(username="demo_admin"),
        client_id=consulting.pk,
        expected_revision=consulting.revision,
        organization_type=OrganizationType.MANUFACTURER,
        reason="Record the example manufacturer's current business type.",
    )
    page.get_by_role("button", name="Send ticket", exact=True).press("Enter")
    expect(page).to_have_url(re.compile(f"{chooser}$"))
    expect(page.get_by_text("That form is no longer offered", exact=False)).to_be_visible()
    expect(page.get_by_text(INSTRUCTIONS, exact=True)).to_have_count(0)
    expect(field(page, FORM_FIELD)).to_have_count(0)
    expect(tile).to_have_count(0)
    assert ServiceRequest.objects.filter(filled_form__template=template).count() == 1
    page.goto(ticket_url)
    expect(page.get_by_text("Weekday mornings", exact=True)).to_be_visible()
    expect(repeat).to_have_count(0)


def test_staff_picker_filters_by_the_organization(page: Page, demo, offer, display):
    from clients.models import Client
    from desk.models import ServiceRequest

    template, consulting = offer
    clinic = Client.objects.get(account_number="EXCLIN")
    form_url = reverse("desk:request-create")
    sign_in(page, "demo_client_services", demo.password)

    # Before staff choose an organization, the picker explains the restriction.
    page.goto(form_url)
    pick(field(page, "Category"), label=template.category.name)
    form = field(page, "Ticket form")
    expect(native_select(form).locator("option")).to_have_text(
        ["No form", GENERAL_FORM, RESTRICTED_LABEL]
    )
    pick(form, label=RESTRICTED_LABEL)
    field(page, FORM_FIELD).fill("Weekday mornings")
    field(page, "Subject").fill("Anonymous sampling appointment")
    field(page, "What the client asked").fill("An anonymous caller wants a morning appointment.")
    page.get_by_role("button", name="Log ticket", exact=True).press("Enter")
    expect(
        page.get_by_text("This form is offered only to selected organizations", exact=False)
    ).to_be_visible()
    expect(field(page, FORM_FIELD)).to_have_count(0)
    assert not ServiceRequest.objects.filter(subject="Anonymous sampling appointment").exists()

    page.goto(form_url)
    pick(field(page, "Organization"), label=clinic.name)
    pick(field(page, "Category"), label=template.category.name)
    expect(native_select(form).locator("option")).to_have_text(["No form", GENERAL_FORM])

    # Selecting the matching type before the category includes the restricted form once.
    page.goto(form_url)
    pick(field(page, "Organization"), label=consulting.name)
    pick(field(page, "Category"), label=template.category.name)
    expect(native_select(form).locator("option")).to_have_text(
        ["No form", GENERAL_FORM, RESTRICTED_LABEL]
    )
    pick(form, label=RESTRICTED_LABEL)
    display("staff-picker", field(page, FORM_FIELD))
    field(page, "Subject").fill("Coordinate a sampling appointment")
    field(page, "What the client asked").fill("The caller would like a morning appointment.")
    field(page, FORM_FIELD).fill("Weekday mornings")
    page.get_by_role("button", name="Log ticket", exact=True).press("Enter")
    expect(page.get_by_text(re.compile(r"Ticket REQ-\d{6} logged"))).to_be_visible()
    created = ServiceRequest.objects.get(subject="Coordinate a sampling appointment")
    assert created.client_id == consulting.pk
    assert created.filled_form.template_id == template.pk
