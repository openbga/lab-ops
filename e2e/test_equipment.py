"""Register and retire synthetic equipment in Chromium.

Pass --screenshots-dir .local/equipment-shots to capture the surfaces at 360, 430 and
1280 pixels in both themes.
"""

import re
import secrets
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import contrast_failures, field, make_user, native_select, pick, theme_samples
from playwright.sync_api import expect
from test_checklists import open_dialog, submit, switch_account
from test_documentation import help_article

from core.lookups import staff_label
from core.models import Lab
from core.modules import set_enabled
from locations.models import INITIAL_LABORATORY_ID, STARTER, PerformingLaboratory
from nonconformance.models import Severity, Source
from nonconformance.services import raise_nonconformance

pytestmark = pytest.mark.django_db(transaction=True)

TAG = "DISP-01"
NAME = "Dispatch scale"
ORIGINAL_NOTE = "Service report reference SR-105."
CORRECTED_NOTE = "Service report reference SR-150."
CORRECTION_REASON = "The original entry transposed the report reference digits."
EDIT_REASON = "The dispatch office updated the equipment schedule and location."
RETIRE_REASON = "The dispatch office removed this item from its inventory."
LINK_REASON = "The register identifies the asset named in the record."
REMOVE_REASON = "The asset tag was entered in error."
RELINK_REASON = "The dispatch office confirmed the asset number."
SCREENSHOT_VIEWS = [(width, theme) for width in (360, 430, 1280) for theme in ("light", "dark")]


@pytest.fixture
def equipment(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    password = secrets.token_urlsafe(20)
    manager = make_user("equipment-manager", password, "admin")
    custodian = make_user("dispatch-custodian", password, "technical")
    manager.first_name, manager.last_name = "Avery", "Morgan"
    custodian.first_name, custodian.last_name = "Riley", "Evans"
    for staff in (manager, custodian):
        staff.save(update_fields=["first_name", "last_name"])
    Lab.objects.create(name="Example Dispatch Laboratory")
    PerformingLaboratory.objects.get_or_create(pk=INITIAL_LABORATORY_ID, defaults=STARTER)
    for key in ("equipment", "nonconformance"):
        set_enabled(
            actor=manager,
            key=key,
            enabled=True,
            expected_revision=0,
            reason="Set up the example dispatch desk.",
        )
    record = raise_nonconformance(
        actor=manager,
        owner=custodian,
        title="Dispatch inventory label discrepancy",
        description="Two asset references appeared for the dispatch scale in the inventory.",
        source=Source.EQUIPMENT,
        severity=Severity.MINOR,
    )
    return password, manager, custodian, record


@pytest.fixture
def capture(page, width, theme, request):
    """Check layout and sampled contrast, and optionally save all view and theme combinations."""
    page.set_viewport_size({"width": width, "height": 900})
    page.emulate_media(color_scheme=theme)
    output = request.config.getoption("--screenshots-dir") if width == 1280 else None
    issues = []

    def capture_surface(surface, dialog=None, *, reveal=None):
        for shot_width, shot_theme in SCREENSHOT_VIEWS if output else [(width, theme)]:
            case = f"equipment-{surface}-{shot_width}-{shot_theme}"
            if output:
                page.set_viewport_size({"width": shot_width, "height": 900})
                page.emulate_media(color_scheme=shot_theme)
            expect(page.locator("html")).to_have_attribute("data-bs-theme", shot_theme)
            if page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"):
                issues.append(f"{case} has horizontal page overflow")
            if dialog is not None and dialog.locator(".modal-body").evaluate(
                "el => el.scrollWidth > el.clientWidth + 1"
            ):
                issues.append(f"{case} has horizontal dialog overflow")
            issues.extend(f"{case} {issue}" for issue in contrast_failures(theme_samples(page)))
            if output:
                if reveal is not None:
                    reveal.scroll_into_view_if_needed()
                page.screenshot(path=Path(output) / f"{case}.png", animations="disabled")
        if output:
            page.set_viewport_size({"width": width, "height": 900})
            page.emulate_media(color_scheme=theme)

    yield capture_surface
    assert not issues, "\n".join(issues)


def main_link(page, label):
    return page.get_by_role("main").get_by_role("link", name=label, exact=True)


def record_heading(page, number):
    return page.get_by_role("heading", name=number, level=1, exact=True)


def open_register(page, width):
    if width < 576:
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu"
        ).press("Enter")
    page.locator("#vr-nav").get_by_role("link", name="Equipment", exact=True).press("Enter")
    expect(record_heading(page, "Equipment")).to_be_visible()


def register_asset(page, custodian, calibration_due, capture):
    from equipment.models import Asset

    opener = page.locator(".vr-page-actions").get_by_role(
        "link", name="Register equipment", exact=True
    )
    dialog = open_dialog(page, opener, "Register equipment")
    expect(dialog).to_have_accessible_name("Register equipment")
    expect(field(dialog, "Tag")).to_be_focused()
    page.keyboard.press("Escape")
    expect(opener).to_be_focused()
    dialog = open_dialog(page, opener, "Register equipment")
    field(dialog, "Tag").fill(TAG)
    field(dialog, "Name").fill(NAME)

    control = dialog.get_by_role("combobox", name=re.compile(r"^Custodian\b"))
    control.press("ArrowDown")
    search = dialog.get_by_role("textbox", name="Filter options")
    expect(search).to_be_focused()
    lookup_path = reverse("lookup", args=["equipment-custodians"])
    with page.expect_response(
        lambda response: (
            urlsplit(response.url).path == lookup_path
            and parse_qs(urlsplit(response.url).query).get("q") == ["Riley"]
        )
    ) as lookup:
        search.fill("Riley")
    assert lookup.value.ok
    option = dialog.get_by_role("option", name=staff_label(custodian), exact=True)
    expect(option).to_be_visible()
    search.press("ArrowDown")
    expect(option).to_have_attribute("aria-selected", "true")
    search.press("Enter")
    expect(native_select(field(dialog, "Custodian"))).to_have_value(str(custodian.pk))

    field(dialog, "Location").fill("Dispatch office")
    field(dialog, "Calibration due").fill(calibration_due.isoformat())
    capture("register", dialog)
    submit(dialog, "Register equipment")
    expect(dialog).to_be_hidden()
    asset = Asset.objects.get(tag=TAG)
    expect(record_heading(page, asset.number)).to_be_visible()
    return asset


def asset_rows(page, number):
    return (
        page.get_by_role("table", name="Due work")
        .get_by_role("row")
        .filter(has=page.get_by_role("link", name=number, exact=True))
    )


def due_row(page, number, kind, due):
    row = asset_rows(page, number).filter(has_text=kind)
    expect(row.locator("time")).to_have_attribute("datetime", due.isoformat())
    return row


def event_panel(page):
    return page.get_by_role("region", name="Events", exact=True)


def record_event(page, occurred, overdue, capture):
    opener = main_link(page, "Record event")
    dialog = open_dialog(page, opener, "Record event")
    help_button = dialog.get_by_role("button", name="Help", exact=True)
    help_button.press("Enter")
    article = help_article(page)
    expect(article).to_have_attribute("data-vr-documentation-id", "equipment-record")
    expect(article).to_contain_text("Record a calibration or maintenance event")
    capture("record-help", dialog)
    page.get_by_role("button", name="Close documentation").press("Enter")
    expect(article).to_be_hidden()
    expect(help_button).to_be_focused()

    pick(field(dialog, "Event type"), label="Maintenance")
    field(dialog, "Event date").fill(occurred.isoformat())
    field(dialog, "Note").fill(ORIGINAL_NOTE)
    date = field(dialog, "Next due date")
    date.fill(occurred.isoformat())
    submit(dialog, "Record event")
    expect(date).to_have_attribute("aria-invalid", "true")
    expect(date).to_be_focused()
    expect(date).to_have_accessible_description(re.compile(r"Enter a date after the event date\."))
    expect(date).to_have_value(occurred.isoformat())
    expect(field(dialog, "Note")).to_have_value(ORIGINAL_NOTE)
    capture("record-validation", dialog)
    date.fill(overdue.isoformat())
    submit(dialog, "Record event")
    expect(dialog).to_be_hidden()

    events = event_panel(page)
    expect(events).to_contain_text(ORIGINAL_NOTE)
    capture("event", reveal=events.get_by_role("heading", name="Events", exact=True))


def correct_event(page, next_due, capture):
    events = event_panel(page)
    opener = events.get_by_role("link", name=re.compile(r"^Correct event\b"))
    dialog = open_dialog(page, opener, "Save changes")
    expect(field(dialog, "Note")).to_have_value(ORIGINAL_NOTE)
    field(dialog, "Note").fill(CORRECTED_NOTE)
    field(dialog, "Next due date").fill(next_due.isoformat())
    field(dialog, "Reason").fill(CORRECTION_REASON)
    capture("correct-event", dialog)
    submit(dialog, "Save changes")
    expect(dialog).to_be_hidden()
    expect(events).to_contain_text(CORRECTED_NOTE)


def link_equipment(page, record, asset, capture):
    page.goto(reverse("nonconformance:detail", args=[record.pk]))
    linked = page.get_by_role("region", name="Linked equipment", exact=True)
    opener = main_link(page, "Link equipment")
    dialog = open_dialog(page, opener, "Link equipment")
    field(dialog, "Equipment tag or number").fill(TAG)
    field(dialog, "Reason").fill(LINK_REASON)
    capture("link", dialog)
    submit(dialog, "Link equipment")
    expect(dialog).to_be_hidden()
    link = linked.get_by_role("link", name=asset.number, exact=True)
    expect(link).to_be_visible()

    dialog = open_dialog(
        page, linked.get_by_role("link", name=f"Remove {asset.number}"), "Remove link"
    )
    field(dialog, "Reason").fill(REMOVE_REASON)
    submit(dialog, "Remove link")
    expect(dialog).to_be_hidden()
    expect(link).to_have_count(0)

    dialog = open_dialog(page, opener, "Link equipment")
    field(dialog, "Equipment tag or number").fill(asset.number)
    field(dialog, "Reason").fill(RELINK_REASON)
    submit(dialog, "Link equipment")
    expect(dialog).to_be_hidden()
    capture("links-on-nonconformance", reveal=linked.get_by_role("heading"))

    link.press("Enter")
    expect(record_heading(page, asset.number)).to_be_visible()
    related = page.get_by_role("region", name="Nonconformances", exact=True)
    back = related.get_by_role("link", name=record.number, exact=True)
    expect(back).to_be_visible()
    capture("links-on-equipment", reveal=related.get_by_role("heading"))
    back.press("Enter")
    expect(record_heading(page, f"{record.number} {record.title}")).to_be_visible()


def open_retired_list(page, width, asset, capture):
    page.goto(reverse("equipment:list"))
    expect(record_heading(page, "Equipment")).to_be_visible()
    expect(main_link(page, asset.number)).to_have_count(0)
    if width < 576:
        page.get_by_role("button", name=re.compile(r"^Filter and sort")).press("Enter")
        filters = page.get_by_role("dialog", name="Filter and sort")
        expect(filters).to_be_focused()
    else:
        filters = page.get_by_role("search", name="Filter equipment", exact=True)
    filters.get_by_role("searchbox").fill(asset.tag)
    pick(field(filters, "Show"), label="Retired")
    filters.get_by_role("button", name="Apply", exact=True).press("Enter")
    expect(main_link(page, asset.number)).to_be_visible()
    capture("retired-list")


@pytest.mark.parametrize(("width", "theme"), [(1280, "light"), (360, "dark")])
def test_register_record_correct_link_and_retire_equipment(page, equipment, width, capture):
    password, manager, custodian, record = equipment
    today = timezone.localdate()
    calibration_due = today + timedelta(days=3)
    maintenance_due = today + timedelta(days=8)
    overdue = today - timedelta(days=1)
    occurred = today - timedelta(days=10)
    due_url = reverse("due:work")

    switch_account(page, manager.username, password)
    open_register(page, width)
    capture("empty")
    asset = register_asset(page, custodian, calibration_due, capture)
    asset_url = reverse("equipment:detail", args=[asset.pk])
    expect(page.get_by_role("main")).to_contain_text(NAME)
    page.goto(reverse("equipment:list"))
    expect(main_link(page, asset.number)).to_be_visible()
    capture("list")

    switch_account(page, custodian.username, password)
    page.goto(due_url)
    first = due_row(page, asset.number, "Calibration", calibration_due)
    first.get_by_role("link", name=asset.number, exact=True).press("Enter")
    expect(record_heading(page, asset.number)).to_be_visible()
    for label in ("Edit equipment", "Retire equipment"):
        expect(main_link(page, label)).to_have_count(0)

    record_event(page, occurred, overdue, capture)
    page.goto(due_url)
    expect(due_row(page, asset.number, "Maintenance", overdue)).to_contain_text("Overdue")
    due_row(page, asset.number, "Calibration", calibration_due)
    capture("due")
    page.goto(asset_url)
    correct_event(page, maintenance_due, capture)
    page.goto(due_url)
    due_row(page, asset.number, "Maintenance", maintenance_due)
    due_row(page, asset.number, "Calibration", calibration_due)

    link_equipment(page, record, asset, capture)
    switch_account(page, manager.username, password)
    page.goto(asset_url)
    edited_due = calibration_due + timedelta(days=2)
    dialog = open_dialog(page, main_link(page, "Edit equipment"), "Save changes")
    field(dialog, "Location").fill("Dispatch inventory room")
    field(dialog, "Calibration due").fill(edited_due.isoformat())
    field(dialog, "Reason").fill(EDIT_REASON)
    capture("edit", dialog)
    submit(dialog, "Save changes")
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("main")).to_contain_text("Dispatch inventory room")
    page.goto(f"{due_url}?scope=oversight")
    due_row(page, asset.number, "Calibration", edited_due)
    due_row(page, asset.number, "Maintenance", maintenance_due)

    page.goto(asset_url)
    dialog = open_dialog(page, main_link(page, "Retire equipment"), "Retire equipment")
    field(dialog, "Reason").fill(RETIRE_REASON)
    capture("retire", dialog)
    submit(dialog, "Retire equipment")
    expect(dialog).to_be_hidden()
    main = page.get_by_role("main")
    expect(main).to_contain_text("Retired")
    expect(main_link(page, "Record event")).to_have_count(0)
    expect(main_link(page, record.number)).to_be_visible()
    capture("retired")
    main_link(page, "Record history").press("Enter")
    expect(record_heading(page, "Record history")).to_be_visible()
    for text in (EDIT_REASON, CORRECTION_REASON, RETIRE_REASON):
        expect(main).to_contain_text(text)
    capture("history")
    pick(field(page, "Earlier revision"), label="Revision 2")
    page.get_by_role("button", name="Compare", exact=True).press("Enter")
    comparison = main.get_by_role("region", name="Revision comparison")
    note = comparison.get_by_role("row").filter(has_text=ORIGINAL_NOTE)
    expect(note).to_contain_text(CORRECTED_NOTE)
    capture("history-comparison", reveal=note)

    switch_account(page, custodian.username, password)
    page.goto(reverse("nonconformance:detail", args=[record.pk]))
    link = page.get_by_role("region", name="Linked equipment").get_by_role(
        "link", name=asset.number, exact=True
    )
    link.press("Enter")
    expect(record_heading(page, asset.number)).to_be_visible()
    expect(main).to_contain_text("Retired")
    page.goto(due_url)
    expect(asset_rows(page, asset.number)).to_have_count(0)
    open_retired_list(page, width, asset, capture)
    assert not page.console_errors, "\n".join(page.console_errors)
