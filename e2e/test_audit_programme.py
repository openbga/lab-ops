"""The internal audit programme in the browser, on the demonstration laboratory: audit staff write a
programme and its items in the form dialog, a supervisor approves it with the password and reads the
revision, an audit is planned from an item, an approved item is edited and another removed with
reasons, a staff member without the audit grant reads it without controls, and the pages fit a
phone in both themes."""

import re
from datetime import timedelta

import pytest
from conftest import DESKTOP, NARROW, Lab
from django.utils import timezone
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

TITLE = "Synthetic audit programme for the browser"
APPROACH = "Synthetic: the quality officer plans each audit and reports to the director."
AREA_ONE = "Synthetic specimen reception"
AREA_TWO = "Synthetic reporting desk"
REASON = "Synthetic: high volume and a recent change of procedure."
TWO_PARTS = "2: one in each of 2 equal parts"
SHOTS = "/tmp/labops-1315-run/shots"

# The journeys that matter at both widths run on a desktop in the light theme and a phone in the
# dark theme (docs/ui-standards.md section 13), not in all four views.
TWO_VIEWS = [
    pytest.param((DESKTOP, "light"), id="desktop-light"),
    pytest.param((NARROW, "dark"), id="phone-dark"),
]


@pytest.fixture(params=TWO_VIEWS)
def two_views(request, page: Page):
    size, theme = request.param
    page.set_viewport_size(size)
    page.emulate_media(color_scheme=theme)
    return size, theme


def sign_in_fresh(page: Page, username: str, demo: Lab):
    page.wait_for_load_state("networkidle")
    page.context.clear_cookies()
    sign_in(page, username, demo.password)


def dialog_of(page: Page):
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    return dialog


def no_sideways_scroll(page: Page, where: str):
    page.wait_for_load_state("networkidle")
    sizes = page.evaluate("() => [document.scrollingElement.scrollWidth, window.innerWidth]")
    if sizes[0] > sizes[1]:
        page.screenshot(path=f"{SHOTS}/overflow-{re.sub('[^a-z0-9]+', '-', where.lower())}.png")
    assert sizes[0] <= sizes[1], f"{where}: page scrolls sideways ({sizes[0]} > {sizes[1]})"


def user(username):
    from accounts.models import User

    return User.objects.get(username=username)


def person(username):
    account = user(username)
    return account.get_full_name() or account.get_username()


def staff_label(username):
    return f"{person(username)} ({username})"


def grant_audit(username):
    """Give an account Can conduct internal audits (no demonstration account holds it)."""
    from django.contrib.auth.models import Permission

    from accounts.roles import AUDIT_CAPABILITY

    account = user(username)
    account.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename=AUDIT_CAPABILITY)
    )
    return account


def programme_titled(title=TITLE):
    from internal_audits.models import Programme

    return Programme.objects.get(title=title)


def current(programme):
    from internal_audits.models import Programme

    return Programme.objects.get(pk=programme.pk)


def written_programme(*, approved=False, items=(AREA_ONE, AREA_TWO)):
    """A programme through the services: written by the supervisor, with the items, approved by
    the supervisor when asked."""
    from internal_audits import programme_services as ps

    today = timezone.localdate()
    actor = user("demo_supervisor")
    programme = ps.create_programme(
        actor=actor,
        title=TITLE,
        period_from=today - timedelta(days=30),
        period_to=today + timedelta(days=334),
        approach=APPROACH,
    )
    for area in items:
        ps.add_item(
            actor=actor,
            programme=current(programme),
            expected_revision=current(programme).revision,
            area=area,
            processes="Synthetic: receipt and labelling.",
            requirements="SYN-CL-4.2",
            audits_due=2,
            factors=["importance", "changes"],
            reason=REASON,
        )
    if approved:
        ps.approve(
            actor=actor,
            programme=current(programme),
            expected_revision=current(programme).revision,
            reason="The planned coverage is sufficient.",
        )
    return current(programme)


def item_row(page: Page, number: int):
    return page.locator(f"#item-{number}")


def add_item_in_dialog(page: Page, area: str, audits_due: str, factors):
    page.get_by_role("link", name="Add an item", exact=True).first.click()
    dialog = dialog_of(page)
    field(dialog, "Area").fill(area)
    field(dialog, "Processes").fill("Synthetic: receipt and labelling.")
    field(dialog, "Requirements and documents").fill("SYN-CL-4.2")
    pick(field(dialog, "Audits in the period"), label=audits_due)
    for factor in factors:
        dialog.get_by_label(factor, exact=True).check()
    field(dialog, "Reason for the frequency").fill(REASON)
    dialog.get_by_role("button", name="Add item", exact=True).click()
    expect(dialog).to_be_hidden()


def test_audit_staff_write_a_programme_and_a_supervisor_approves_it(
    page: Page, demo: Lab, two_views
):
    size, theme = two_views
    where = f"{size['width']} px, {theme}"
    today = timezone.localdate()
    grant_audit("demo_technical")

    # An audit staff member who is not a supervisor writes the programme and its items.
    sign_in(page, "demo_technical", demo.password)
    page.goto("/audits/programmes/")
    page.get_by_role("link", name="Write a programme", exact=True).click()
    dialog = dialog_of(page)
    field(dialog, "Title").fill(TITLE)
    field(dialog, "Period from").fill((today - timedelta(days=30)).isoformat())
    field(dialog, "Period to").fill((today + timedelta(days=334)).isoformat())
    field(dialog, "Methods, responsibilities and reporting").fill(APPROACH)
    dialog.get_by_role("button", name="Write programme", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("heading", level=1)).to_contain_text(TITLE)
    expect(page.get_by_text("Draft", exact=True).first).to_be_visible()
    expect(page.get_by_role("link", name="Approve programme")).to_have_count(0)
    programme = programme_titled()
    path = f"/audits/programmes/{programme.pk}/"
    expect(page).to_have_url(re.compile(re.escape(path) + r"$"))

    add_item_in_dialog(page, AREA_ONE, TWO_PARTS, ["Importance and risk", "Changes affecting it"])
    add_item_in_dialog(page, AREA_TWO, "1: once in the period", ["Complaints"])
    expect(item_row(page, 1)).to_contain_text(AREA_ONE)
    expect(item_row(page, 1)).to_contain_text("2 in the period")
    expect(item_row(page, 1)).to_contain_text("Importance and risk, Changes affecting it")
    expect(item_row(page, 1)).to_contain_text(REASON)
    expect(item_row(page, 2)).to_contain_text(AREA_TWO)
    expect(item_row(page, 2)).to_contain_text("Complaints")
    expect(item_row(page, 1)).to_contain_text("Waiting for approval")
    expect(item_row(page, 2)).to_contain_text("Waiting for approval")
    expect(page.locator(".vr-status", has_text="Draft").first).to_be_visible()
    no_sideways_scroll(page, f"draft programme, {where}")
    current_programme = current(programme)
    assert current_programme.status == "draft"
    assert current_programme.created_by.username == "demo_technical"

    # A supervisor approves it in the signing dialog, entering the password again.
    sign_in_fresh(page, "demo_supervisor", demo)
    page.goto(path)
    page.get_by_role("link", name="Approve programme", exact=True).click()
    dialog = dialog_of(page)
    expect(dialog).to_contain_text("What you sign")
    expect(dialog).to_contain_text(AREA_ONE)
    expect(dialog).to_contain_text(AREA_TWO)
    no_sideways_scroll(page, f"signing dialog, {where}")
    field(dialog, "Reason").fill("The planned coverage is sufficient.")
    submit = dialog.get_by_role("button", name="Approve programme", exact=True)
    submit.click()
    expect(dialog).to_contain_text(
        "Enter your password to sign."
    )  # the password is asked every time
    field(dialog, "Your username").fill("demo_supervisor")
    field(dialog, "Your password").fill(demo.password)
    submit.click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Approved", exact=True).first).to_be_visible()
    expect(page.get_by_text("Revision 1 approved").first).to_be_visible()
    expect(page.get_by_role("link", name="Approve programme")).to_have_count(0)
    first = item_row(page, 1)
    expect(first).not_to_contain_text("Waiting for approval")
    parts = first.locator("ul.list-unstyled > li")
    expect(parts).to_have_count(2)  # two equal parts of the period
    expect(parts.first).to_contain_text(re.compile(r"\d{4}-\d{2}-\d{2} to"))
    expect(item_row(page, 2).locator("ul.list-unstyled > li")).to_have_count(1)
    revisions = page.locator("table[aria-labelledby=revisions-heading] tbody tr")
    expect(revisions).to_have_count(1)
    assert current(programme).approved_revision == 1
    no_sideways_scroll(page, f"approved programme, {where}")

    # The revision page shows what was signed.
    revisions.get_by_role("link", name="Revision 1").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("Revision 1")
    expect(page.locator("main")).to_contain_text(AREA_ONE)
    expect(page.locator("main")).to_contain_text(AREA_TWO)
    expect(page.locator("main")).to_contain_text(person("demo_supervisor"))
    expect(page.locator("main")).to_contain_text("Checksum")
    expect(page.locator("main")).not_to_contain_text("Does not match what was signed")
    no_sideways_scroll(page, f"revision page, {where}")
    assert page.console_errors == []


def test_planning_an_audit_from_an_item_prefills_it_and_shows_in_the_coverage(
    page: Page, demo: Lab
):
    from internal_audits.models import Audit, AuditCoverage

    page.set_viewport_size(DESKTOP)
    page.emulate_media(color_scheme="light")
    programme = written_programme(approved=True)
    item = programme.items.get(number=1)
    today = timezone.localdate()

    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/audits/programmes/{programme.pk}/")
    item_row(page, 1).get_by_role("link", name=re.compile("^Plan an audit")).click()
    dialog = dialog_of(page)
    ticked = dialog.get_by_label(re.compile(r"Synthetic specimen reception"))
    expect(ticked.first).to_be_checked()
    expect(field(dialog, "Areas audited")).to_have_value(AREA_ONE)
    # The second item is offered but not ticked.
    expect(dialog.get_by_label(re.compile(AREA_TWO))).not_to_be_checked()

    title = "Synthetic audit planned from the programme"
    field(dialog, "Title").fill(title)
    field(dialog, "Audit criteria").fill("Synthetic: the reception procedure.")
    field(dialog, "Planned from").fill((today + timedelta(days=3)).isoformat())
    field(dialog, "Planned to").fill((today + timedelta(days=4)).isoformat())
    pick(field(dialog, "Team responsible"), label="Accessioning")
    pick(field(dialog, "Manager"), label=staff_label("demo_technical"))
    pick(field(dialog, "Lead auditor"), label=person("demo_supervisor"))
    dialog.get_by_role("button", name="Plan audit", exact=True).click()
    expect(page.get_by_text("Audit planned.")).to_be_visible()
    audit = Audit.objects.get(title=title)
    assert AuditCoverage.objects.filter(audit=audit, item=item, removed_at__isnull=True).exists()
    expect(page.locator("main")).to_contain_text("Planned from the programme")
    link = page.get_by_role("link", name=re.compile(rf"{programme.number} item 1"))
    expect(link).to_be_visible()
    expect(page.locator("main")).to_contain_text(AREA_ONE)

    link.click()
    expect(item_row(page, 1).get_by_role("link", name=audit.number)).to_have_count(1)
    expect(item_row(page, 2).get_by_role("link", name=audit.number)).to_have_count(0)
    assert page.console_errors == []


def test_editing_and_removing_items_of_an_approved_programme_ask_for_a_reason(
    page: Page, demo: Lab
):
    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme="light")
    programme = written_programme(approved=True)
    path = f"/audits/programmes/{programme.pk}/"
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(path)
    expect(page.get_by_text("Approved", exact=True).first).to_be_visible()

    # Editing an approved item needs a reason for the change.
    row = item_row(page, 1)
    row.get_by_role("button", name="Actions", exact=True).click()
    row.locator(".dropdown-menu.show").get_by_role("link", name="Edit item 1").click()
    dialog = dialog_of(page)
    field(dialog, "Reason for the frequency").fill("Synthetic: the volume doubled.")
    submit = dialog.get_by_role("button", name="Save item", exact=True)
    submit.click()
    expect(dialog).to_contain_text("required")
    no_sideways_scroll(page, "edit item dialog with an error")
    field(dialog, "Reason for the change").fill("Synthetic: volume review.")
    submit.click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Changed since approval").first).to_be_visible()
    expect(item_row(page, 1)).to_contain_text("Synthetic: the volume doubled.")
    expect(page.locator("#history-heading")).to_be_visible()
    assert current(programme).status == "changed"

    # Removing an item needs a reason and lists it under Removed items.
    row = item_row(page, 2)
    row.get_by_role("button", name="Actions", exact=True).click()
    row.locator(".dropdown-menu.show").get_by_role("link", name="Remove item 2").click()
    dialog = dialog_of(page)
    expect(dialog).to_contain_text(AREA_TWO)
    submit = dialog.get_by_role("button", name="Remove item", exact=True)
    submit.click()
    expect(dialog).to_contain_text("required")
    field(dialog, "Reason").fill("Synthetic: merged into reception.")
    submit.click()
    expect(dialog).to_be_hidden()
    removed = page.locator("table[aria-labelledby=removed-heading] tbody tr")
    expect(removed).to_have_count(1)
    expect(removed).to_contain_text(AREA_TWO)
    expect(removed).to_contain_text("Synthetic: merged into reception.")
    expect(page.locator("table[aria-labelledby=coverage-heading] tbody tr")).to_have_count(1)
    no_sideways_scroll(page, "programme with a removed item")
    assert page.console_errors == []


def test_a_staff_member_without_the_audit_grant_reads_the_programme(page: Page, demo: Lab):
    programme = written_programme(approved=True)
    sign_in(page, "demo_client_services", demo.password)
    page.goto("/audits/programmes/")
    expect(page.get_by_role("link", name="Write a programme")).to_have_count(0)
    page.get_by_role("link", name=programme.number, exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(TITLE)
    expect(item_row(page, 1)).to_contain_text(AREA_ONE)
    for name in ("Edit programme", "Add an item", "Approve programme", "Plan an audit"):
        expect(page.get_by_role("link", name=re.compile(f"^{name}"))).to_have_count(0)
    expect(page.get_by_role("button", name="Approve programme")).to_have_count(0)
    expect(item_row(page, 1).get_by_role("link")).to_have_count(0)
    expect(item_row(page, 1).get_by_role("button", name="Actions")).to_have_count(0)
    for suffix in ("edit/", "items/new/", "approve/"):
        response = page.goto(f"/audits/programmes/{programme.pk}/{suffix}")
        assert response.status == 403, suffix
    page.wait_for_load_state("networkidle")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_programme_pages_fit_a_phone_and_the_dialog_opens_and_cancels(
    page: Page, demo: Lab, theme
):
    from internal_audits.models import Programme

    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme=theme)
    # The seeded programme has revisions, audits planned from its items and overdue parts.
    programme = Programme.objects.order_by("pk").first()
    sign_in(page, "demo_supervisor", demo.password)

    page.goto("/audits/programmes/")
    expect(page.get_by_role("link", name=programme.number, exact=True)).to_be_visible()
    no_sideways_scroll(page, f"programme list, 390 px, {theme}")

    page.get_by_role("link", name=programme.number, exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(programme.title)
    no_sideways_scroll(page, f"programme page, 390 px, {theme}")
    for name in ("Edit programme", "Add an item"):
        link = page.get_by_role("link", name=name, exact=True).first
        height = link.bounding_box()["height"]
        assert height >= 24, f"{name}: touch target {height} px high"

    page.get_by_role("link", name="Edit programme", exact=True).click()
    dialog = dialog_of(page)
    expect(field(dialog, "Title")).to_have_value(programme.title)
    no_sideways_scroll(page, f"edit programme dialog, 390 px, {theme}")
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page).to_have_url(re.compile(rf"/audits/programmes/{programme.pk}/$"))

    page.get_by_role("link", name=re.compile("^Revision 1")).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("Revision 1")
    no_sideways_scroll(page, f"revision page, 390 px, {theme}")
    assert page.console_errors == []
