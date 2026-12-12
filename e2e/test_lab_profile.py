"""Staff open a performing laboratory from the directory and see its own profile and changes."""

import io
import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, pick, sign_in, sign_out
from PIL import Image
from playwright.sync_api import Page, expect
from test_phone_layout import check

from accounts.models import User
from core.lookups import staff_label
from core.models import AuditEvent, LabCertificate
from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory
from locations.services import save_laboratory

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def performing_laboratories(demo):
    additional = save_laboratory(
        actor=User.objects.get(username="demo_admin"),
        name="Example Coastal Laboratory",
        code="COAST",
        timezone="America/Los_Angeles",
        address_line1="41 Synthetic Avenue",
        all_regions=True,
        regions=[],
    )
    return PerformingLaboratory.objects.get(pk=INITIAL_LABORATORY_ID), additional


def png(size, colour):
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, format="PNG")
    return buffer.getvalue()


def expect_path(page, path):
    expect(page).to_have_url(re.compile(rf"{re.escape(path)}$"))


def open_directory(page, *, phone=False):
    if phone:
        page.get_by_role("button", name="Menu", exact=True).click()
        # The opening transition moves focus to the drawer before links take keyboard focus.
        expect(page.locator("#vr-nav")).to_be_focused()
    link = page.locator("#vr-nav").get_by_role("link", name="Regions and laboratories", exact=True)
    link.focus()
    expect(link).to_be_focused()
    link.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text("Regions and laboratories")
    return page.get_by_role("main")


def test_initial_laboratory_contact_details_and_logo_appear_on_the_client_portal(page: Page, demo):
    laboratory = PerformingLaboratory.objects.get(pk=INITIAL_LABORATORY_ID)
    seeded = laboratory.logo
    assert seeded is not None
    profile_path = reverse("lab-profile", args=[laboratory.pk])

    sign_in(page, "demo_admin", demo.password)
    # A saved bookmark for the former profile opens the initial laboratory's current profile.
    assert page.goto("/lab/profile/").status == 200
    expect_path(page, profile_path)
    expect(page.get_by_role("heading", level=1)).to_have_text(laboratory.name)
    main = page.get_by_role("main")
    expect(main).to_contain_text("200 Example Way")
    expect(main.locator("img.vr-lab-logo")).to_be_visible()

    main.get_by_role("link", name="Edit contact details", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    field(dialog, "Phone").fill("555-0188")
    dialog.get_by_role("button", name="Save changes", exact=True).click()
    expect(main).to_contain_text("555-0188")
    expect_path(page, profile_path)

    main.get_by_role("link", name="Replace logo", exact=True).click()
    expect(dialog).to_be_visible()
    dialog.locator("input[type=file]").set_input_files(
        {"name": "wide.png", "mimeType": "image/png", "buffer": png((300, 100), (20, 90, 140))}
    )
    dialog.get_by_role("button", name="Replace logo", exact=True).click()
    expect(page.get_by_text("Logo saved.")).to_be_visible()
    preview = main.locator("img.vr-lab-logo")
    expect(preview).to_be_visible()
    assert preview.evaluate("el => el.complete && el.naturalWidth") == 300
    assert page.request.get(reverse("lab-logo-image", args=[seeded.sha256])).status == 200
    assert page.console_errors == []
    sign_out(page)

    sign_in(page, "demo_client", demo.password)
    portal = page.get_by_role("main")
    expect(portal).to_contain_text("555-0188")
    expect(portal).to_contain_text("200 Example Way")
    logo = portal.get_by_role("img", name=re.compile(r" logo$"))
    expect(logo).to_be_visible()
    assert logo.evaluate("el => el.complete && el.naturalWidth") == 300
    laboratory.refresh_from_db()
    assert page.request.get(reverse("lab-logo-image", args=[laboratory.logo.sha256])).status == 200
    assert page.request.get(reverse("lab-logo-image", args=[seeded.sha256])).status == 404
    assert page.console_errors == []
    assert page.goto(profile_path).status == 403


def test_selected_laboratory_keeps_its_own_profile_and_history(
    page: Page, demo, performing_laboratories, view: View
):
    initial, coastal = performing_laboratories
    initial_path = reverse("lab-profile", args=[initial.pk])
    coastal_path = reverse("lab-profile", args=[coastal.pk])
    dialog = page.locator("#vr-form-dialog")
    sign_in(page, "demo_admin", demo.password)
    directory = open_directory(page, phone=view.phone)
    expect(directory.get_by_role("region", name="Optional modules")).to_be_visible()
    row_link = directory.get_by_role("link", name=coastal.name, exact=True)
    expect(row_link).to_have_attribute("href", coastal_path)
    row_link.press("Enter")
    expect_path(page, coastal_path)
    expect(page.get_by_role("heading", level=1)).to_have_text(coastal.name)
    main = page.get_by_role("main")
    expect(main).to_contain_text("41 Synthetic Avenue")
    expect(main).not_to_contain_text("200 Example Way")
    expect(main.get_by_role("region", name="Optional modules")).to_have_count(0)
    expect(main.get_by_text("No logo", exact=True)).to_be_visible()

    edit_routing = page.get_by_role("link", name="Edit laboratory", exact=True)
    edit_routing.press("Enter")
    expect(dialog).to_be_visible()
    street = field(dialog, "Street address")
    expect(street).to_have_value("41 Synthetic Avenue")
    street.fill("43 Synthetic Avenue")
    reason = "The coastal laboratory moved to the neighboring building."
    field(dialog, "Reason for change").fill(reason)
    dialog.get_by_role("button", name="Save changes", exact=True).press("Enter")
    expect_path(page, coastal_path)
    expect(main).to_contain_text("43 Synthetic Avenue")

    edit_details = main.get_by_role("link", name="Edit contact details", exact=True)
    edit_details.press("Enter")
    phone = field(dialog, "Phone")
    expect(phone).to_be_focused()
    if view.phone:
        problems = []
        check(page, "contact details dialog", problems)
        assert not problems, "\n".join(problems)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(edit_details).to_be_focused()
    edit_details.press("Enter")
    phone.fill("555-0196")
    dialog.get_by_role("button", name="Save changes", exact=True).press("Enter")
    expect(main).to_contain_text("555-0196")
    expect_path(page, coastal_path)

    main.get_by_role("link", name="Privacy contact", exact=True).press("Enter")
    expect(field(dialog, "Name or office")).to_have_value("")
    field(dialog, "Name or office").fill("Coastal Privacy Desk")
    field(dialog, "Reason").fill("The coastal laboratory assigned its privacy contact.")
    dialog.get_by_role("button", name="Save changes", exact=True).press("Enter")
    expect(main).to_contain_text("Coastal Privacy Desk")
    expect_path(page, coastal_path)

    main.get_by_role("link", name="Upload logo", exact=True).press("Enter")
    dialog.locator("input[type=file]").set_input_files(
        {"name": "coastal.png", "mimeType": "image/png", "buffer": png((96, 96), (20, 140, 90))}
    )
    dialog.get_by_role("button", name="Upload logo", exact=True).click()
    expect(page.get_by_text("Logo saved.")).to_be_visible()
    expect(main.locator("img.vr-lab-logo")).to_be_visible()
    expect_path(page, coastal_path)

    main.get_by_role("link", name="Add certificate", exact=True).first.press("Enter")
    authority = "Example Coastal Health Office"
    number = "EX-COASTAL-0001"
    owner = User.objects.get(username="demo_supervisor")
    pick(field(dialog, "Type"), label="Licence")
    field(dialog, "Issuing authority").fill(authority)
    field(dialog, "Certificate or laboratory ID").fill(number)
    pick(field(dialog, "Owner"), label=staff_label(owner))
    field(dialog, "Valid until").fill("2025-12-31")
    evidence = png((80, 80), (80, 90, 170))
    dialog.locator("input[type=file]").set_input_files(
        {"name": "example-licence.png", "mimeType": "image/png", "buffer": evidence}
    )
    dialog.get_by_role("button", name="Add certificate", exact=True).click()
    expect(page.get_by_text("Certificate added.")).to_be_visible()
    expect_path(page, coastal_path)
    expect(main.get_by_role("row", name=re.compile(authority))).to_contain_text("Expired")
    certificate = LabCertificate.objects.get(laboratory=coastal, number=number)
    assert certificate.kind == LabCertificate.Kind.LICENCE and certificate.owner == owner
    wrong_lab_edit = reverse("lab-certificate-edit", args=[initial.pk, certificate.pk])
    assert page.request.get(wrong_lab_edit).status == 404
    if view.phone:
        problems = []
        check(page, "performing laboratory profile", problems)
        assert not problems, "\n".join(problems)

    assert page.goto(reverse("locations:certificates")).status == 200
    row = main.get_by_role("row", name=re.compile(number))
    link = row.get_by_role("link", name=coastal.name, exact=True)
    certificate_panel_path = f"{coastal_path}#certificates-heading"
    expect(link).to_have_attribute("href", certificate_panel_path)
    expect(main).to_contain_text("Example Accreditation Body")
    if view.phone:
        main.get_by_role("button", name="Filter and sort").click()
    filters = main.get_by_role("search", name="Filter certificates")
    pick(field(filters, "Type"), label="Licence")
    filters.get_by_role("button", name="Apply").press("Enter")
    expect(main).not_to_contain_text("Example Accreditation Body")
    expect(row).to_contain_text("Licence")
    expect(row).to_contain_text(owner.get_full_name() or owner.get_username())
    with page.expect_download() as downloaded:
        row.get_by_role("link", name=re.compile("^Download evidence")).press("Enter")
    assert downloaded.value.suggested_filename == (
        f"laboratory-credential-{certificate.evidence_id}.png"
    )
    assert downloaded.value.path().read_bytes() == evidence
    link.press("Enter")
    expect_path(page, certificate_panel_path)

    main.get_by_role("row", name=re.compile(authority)).get_by_role(
        "link", name=re.compile("^Remove")
    ).press("Enter")
    confirm = page.get_by_role("dialog", name=re.compile(r"^Remove certificate\b"))
    expect(confirm).to_be_visible()
    field(confirm, "Reason").fill("The laboratory no longer holds this licence.")
    confirm.get_by_role("button", name=re.compile(r"^Remove certificate\b")).press("Enter")
    expect(page.get_by_text(f"Removed certificate {authority} {number}.")).to_be_visible()
    expect_path(page, coastal_path)
    expect(main.get_by_role("row", name=re.compile(authority))).to_have_count(0)
    history = main.get_by_role("region", name="History", exact=True)
    expect(history).to_contain_text(number)
    expect(history).to_contain_text("Coastal Privacy Desk")
    expect(history).to_contain_text("The laboratory no longer holds this licence.")
    expect(
        history.get_by_role("link", name=re.compile("^Download earlier evidence"))
    ).to_be_visible()
    assert list(
        AuditEvent.objects.filter(actor__username="demo_admin", action__startswith="lab.")
        .order_by("occurred_at")
        .values_list("action", flat=True)
    )[-6:] == [
        "lab.profile_changed",
        "lab.contact_changed",
        "lab.logo_changed",
        "lab.certificate_added",
        "lab.certificate_file_downloaded",
        "lab.certificate_removed",
    ]

    assert page.goto(initial_path).status == 200
    expect(main).to_contain_text(initial.phone)
    expect(main).to_contain_text("200 Example Way")
    expect(main).to_contain_text("Compliance Office")
    for coastal_detail in (number, "Coastal Privacy Desk", "555-0196", "43 Synthetic Avenue"):
        expect(main).not_to_contain_text(coastal_detail)
    expect(main.locator("img.vr-lab-logo")).to_have_attribute(
        "src", reverse("lab-logo-image", args=[initial.logo.sha256])
    )
    assert page.console_errors == []

    page.context.clear_cookies()
    sign_in(page, "demo_client", demo.password)
    expect(main).to_contain_text(initial.phone)
    expect(main).not_to_contain_text("555-0196")
    expect(main).not_to_contain_text("43 Synthetic Avenue")
    portal_logo = main.get_by_role("img", name=re.compile(r" logo$"))
    expect(portal_logo).to_have_attribute(
        "src", reverse("lab-logo-image", args=[initial.logo.sha256])
    )
    coastal.refresh_from_db()
    assert page.request.get(reverse("lab-logo-image", args=[coastal.logo.sha256])).status == 404
    assert page.request.get(coastal_path).status == 403


def test_staff_open_a_read_only_profile_from_the_directory(
    page: Page, sign_in_as, performing_laboratories
):
    _, coastal = performing_laboratories
    sign_in_as("supervisor")
    directory = open_directory(page)
    for label in ("Add laboratory", "Add region"):
        expect(directory.get_by_role("link", name=label, exact=True)).to_have_count(0)
    for label in ("Optional modules", "Recent changes"):
        expect(directory.get_by_role("region", name=label)).to_have_count(0)
    directory.get_by_role("link", name=coastal.name, exact=True).press("Enter")
    expect_path(page, reverse("lab-profile", args=[coastal.pk]))
    main = page.get_by_role("main")
    expect(main.get_by_text("No logo", exact=True)).to_be_visible()
    expect(main.locator("img.vr-lab-logo")).to_have_count(0)
    for label in ("Edit laboratory", "Edit contact details", "Upload logo", "Add certificate"):
        expect(main.get_by_role("link", name=label, exact=True)).to_have_count(0)
    for route in (
        "locations:laboratory-edit",
        "lab-profile-edit",
        "lab-logo-edit",
        "lab-certificate-create",
    ):
        assert page.request.get(reverse(route, args=[coastal.pk])).status == 403, route
    assert page.request.get(reverse("locations:certificates")).status == 403
