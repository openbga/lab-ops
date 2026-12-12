"""Synthetic reading journeys, their downloads, help, keyboard and scriptless surfaces."""

import hashlib
import re
from urllib.parse import urlsplit

import pytest
from django.urls import reverse
from helpers import contrast_failures, field, sign_in, theme_samples
from playwright.sync_api import expect
from signing_helpers import fill_signature

from documents.models import Document, ReadingRequest

pytestmark = pytest.mark.django_db(transaction=True)


def address(route, *records):
    return reverse(f"documents:{route}", args=[record.pk for record in records])


def document():
    return Document.objects.get(number="POL-PRIV-001")


def check_surface(page, view, route, *, submit=None):
    dialog = page.locator("#vr-form-dialog")
    if submit:
        expect(dialog).to_be_visible()
        button = dialog.get_by_role("button", name=submit, exact=True)
        expect(button).to_be_enabled()
        bounds = button.bounding_box()
        assert 0 <= bounds["x"] < bounds["x"] + bounds["width"] <= view.viewport["width"] + 1
        assert 0 <= bounds["y"] < bounds["y"] + bounds["height"] <= view.viewport["height"] + 1
        if view.phone:
            assert bounds["height"] >= 43.5
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    assert page.evaluate("document.scrollingElement.scrollWidth") <= view.viewport["width"]
    assert not contrast_failures(theme_samples(page))
    toolbar = dialog if submit else page.locator(".vr-topbar")
    toggle = toolbar.locator("[data-vr-documentation-toggle]")
    toggle.click()
    help_panel = page.locator("#vr-documentation")
    expect(help_panel.locator("[data-vr-documentation-id]")).to_have_attribute(
        "data-vr-documentation-id", f"documents-{route}"
    )
    expect(help_panel.get_by_role("heading", level=2)).to_be_visible()
    help_panel.get_by_role("button", name="Close documentation").click()
    expect(toggle).to_be_focused()


def test_reader_sees_the_signed_file_and_validation_help_in_each_view(page, demo, view):
    policy = document()
    version = policy.versions.get(label="2")
    sign_in(page, "demo_client_services", demo.password)
    page.goto(address("to-read"))
    check_surface(page, view, "to-read")
    current_tab = page.get_by_role("navigation", name="Controlled documents lists").get_by_role(
        "link", name="To read"
    )
    expect(current_tab).to_have_attribute("aria-current", "page")
    row_link = page.get_by_role("link", name=policy.number, exact=True)
    row_link.click()
    dialog = page.locator("#vr-form-dialog")
    check_surface(page, view, "acknowledge", submit="Sign acknowledgement")
    with page.expect_download() as downloaded:
        dialog.get_by_role("link", name="download version 2").click()
    digest = hashlib.sha256(downloaded.value.path().read_bytes()).hexdigest()
    expect(dialog.get_by_text(digest, exact=True)).to_be_visible()
    assert downloaded.value.suggested_filename == version.download_name
    field(dialog, "Reason").fill("Confirm reading of the revised version.")
    fill_signature(dialog, "demo_client_services", "This is the wrong synthetic password")
    dialog.get_by_role("button", name="Sign acknowledgement").click()
    expect(dialog.get_by_text("Incorrect password.", exact=True).first).to_be_visible()
    expect(field(dialog, "Your password")).to_have_value("")
    expect(field(dialog, "Your password")).to_be_focused()
    assert not ReadingRequest.objects.filter(
        version=version, person__username="demo_client_services", sign_off__isnull=False
    ).exists()
    page.goto(address("to-read") + "?q=A-number-that-is-absent")
    expect(page.get_by_text("Nothing matches", exact=True)).to_be_visible()
    page.goto(address("to-read") + "?show=acknowledged")
    match = page.get_by_role("table").locator("tbody tr").filter(has_text=policy.number)
    expect(match).to_contain_text("Acknowledged")
    expect(match.get_by_role("link", name=policy.number)).to_have_attribute(
        "href", address("detail", policy)
    )
    assert page.console_errors == []


def test_managers_read_and_manage_assignments_in_each_view(page, demo, view):
    policy = document()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(address("detail", policy))
    panel = page.get_by_role("region", name="Reading", exact=True)
    expect(panel.get_by_role("table", name="Assigned for reading")).to_contain_text("Quality")
    check_surface(page, view, "detail")
    for opener, route, submit in (
        (panel.get_by_role("link", name="Assign for reading"), "reading-assign", "Assign"),
        (panel.get_by_role("link", name="Remove Quality"), "reading-remove", "Remove assignment"),
    ):
        opener.click()
        check_surface(page, view, route, submit=submit)
        page.keyboard.press("Escape")
        expect(page.locator("#vr-form-dialog")).to_be_hidden()
        expect(opener).to_be_focused()

    panel.get_by_role("link", name=re.compile("^Version 2")).click()
    check_surface(page, view, "version-reading")
    asked = page.get_by_role("table", name=re.compile("^People asked"))
    expect(asked.locator("tbody tr").filter(has_text="Demo Supervisor")).to_contain_text(
        "Acknowledged"
    )
    expect(asked.locator("tbody tr").filter(has_text="Demo Account Manager")).to_contain_text(
        "Not yet acknowledged"
    )
    with page.expect_download() as exported:
        page.get_by_role("link", name="Export CSV").click()
    assert re.fullmatch(
        r"POL-PRIV-001-version-2-reading-\d{8}-\d{6}\.csv", exported.value.suggested_filename
    )
    manual = Document.objects.get(number="EXT-ANA-002")
    page.goto(address("version-reading", manual, manual.versions.get(label="7.3")))
    expect(page.get_by_text("Nobody asked", exact=True)).to_be_visible()
    assert page.console_errors == []


def test_cancel_from_the_document_has_the_acknowledgement_helps_destination(page, demo):
    """Adapted (round 1 resolution): the help now says Cancel returns to the page the form was
    opened from (here the document), or, on the form's own page, to To read."""
    policy = document()
    sign_in(page, "demo_client_services", demo.password)
    page.goto(address("detail", policy))
    page.get_by_role("link", name="Read and acknowledge version 2").click()
    dialog = page.locator("#vr-form-dialog")
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    expect(dialog).to_be_hidden()
    assert urlsplit(page.url).path == address("detail", policy)


@pytest.mark.xfail(
    strict=True,
    reason="Documented limit (round 1 finding 7): the Person field is a searchable list of "
    "people (core.lookups.RemoteSelect), which needs script, as every such list does; the help "
    "says to assign a team without it.",
)
@pytest.mark.browser_context_args(java_script_enabled=False)
def test_scriptless_assign_page_lets_a_supervisor_select_a_person(page, demo):
    policy = document()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(address("reading-assign", policy))
    expect(page.get_by_role("heading", level=1, name="Assign for reading")).to_be_visible()
    person = page.get_by_label("Person", exact=True)
    expect(person).to_be_visible()
    assert person.locator("option:not([value=''])").count() > 0, (
        f"Person choices on the fallback page: {person.locator('option').all_text_contents()}"
    )


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_breadcrumbs_name_the_section_and_the_parent_tab(page, demo):
    """The page-level trail remains available on the server-rendered form pages."""
    policy = document()
    version = policy.versions.get(label="2")
    assignment = policy.reading_assignments.get(team__name="Quality", removed_at__isnull=True)
    sign_in(page, "demo_supervisor", demo.password)
    problems = []
    for route, tab, records in [
        ("detail", "Documents", [policy]),
        ("reading-assign", "Documents", [policy]),
        ("reading-remove", "Documents", [policy, assignment]),
        ("version-reading", "Documents", [policy, version]),
        ("acknowledge", "To read", [policy, version]),
    ]:
        if route == "acknowledge":
            page.context.clear_cookies()
            sign_in(page, "demo_client_services", demo.password)
        response = page.goto(address(route, *records))
        assert response.status == 200
        trail = page.get_by_role("navigation", name="Breadcrumb")
        labels = trail.get_by_role("listitem").all_text_contents()
        if labels[:2] != ["Controlled documents", tab]:
            problems.append((route, labels))
        else:
            first, second = trail.get_by_role("listitem").all()[:2]
            expect(first.get_by_role("link")).to_have_count(0)
            target = address("to-read" if tab == "To read" else "list")
            expect(second.get_by_role("link")).to_have_attribute("href", target)
    assert not problems, f"Missing section or parent tab in these breadcrumbs: {problems}"
