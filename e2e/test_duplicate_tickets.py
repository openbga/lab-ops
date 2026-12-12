"""Review and close a duplicate, then follow the reciprocal links in both workspaces."""

import re
import secrets
from pathlib import Path

import pytest
from django.urls import reverse
from helpers import field, make_user, sign_in, sign_out
from playwright.sync_api import Page, expect

from attachments.inspection import inspect_bytes
from attachments.services import create_request_with_files
from clients.models import Client, PortalAccess
from core.models import Lab
from desk.models import Status
from desk.services import create_request
from taxonomy.models import RequestCategory

pytestmark = pytest.mark.django_db(transaction=True)

ACTION = "Mark as duplicate"
NUMBER_LABEL = "Ticket number to continue"
REVIEW = "Review tickets"
CONFIRM = "Close as duplicate"
CLOSED = "Closed as a duplicate"
SOURCE_MESSAGE = "The front desk has a copy of the delivery note."
ATTACHMENT_CONTENT = b"Example delivery note for an empty return box."
CONTINUING_MESSAGE = "Please arrange collection of our empty return box."
SIZES = [
    {"width": 360, "height": 780},
    {"width": 430, "height": 900},
    {"width": 1280, "height": 860},
]


def check_layout(page, size, theme, dialog=None):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    for dismiss in page.locator(".alert-dismissible > .btn-close:visible").all():
        assert dismiss.evaluate("""button => {
            const box = button.getBoundingClientRect();
            const banner = button.parentElement.getBoundingClientRect();
            return box.top >= banner.top && box.bottom <= banner.bottom &&
                box.right <= banner.right && box.width >= 44 && box.height >= 44;
        }""")
    if dialog is not None:
        assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        submit = dialog.locator('button[type="submit"]')
        bounds = submit.bounding_box()
        assert bounds
        assert 0 <= bounds["x"] < bounds["x"] + bounds["width"] <= size["width"] + 1
        assert 0 <= bounds["y"] < bounds["y"] + bounds["height"] <= size["height"] + 1
        if size["width"] < 576:
            assert bounds["height"] >= 43.5


def capture(page, directory, phase, size, theme, dialog=None):
    check_layout(page, size, theme, dialog)
    if directory is None:
        return
    for viewport in SIZES:
        page.set_viewport_size(viewport)
        for scheme in ("light", "dark"):
            page.emulate_media(color_scheme=scheme)
            check_layout(page, viewport, scheme, dialog)
            page.screenshot(path=directory / f"{viewport['width']}-{scheme}-{phase}.png")
    page.set_viewport_size(size)
    page.emulate_media(color_scheme=theme)
    check_layout(page, size, theme, dialog)


def check_help(page, dialog):
    help_button = dialog.get_by_role("button", name="Help", exact=True)
    help_button.press("Enter")
    panel = page.locator("#vr-documentation")
    article = panel.locator("[data-vr-documentation-id]")
    expect(article).to_have_attribute("data-vr-documentation-id", "desk-request-duplicate")
    heading = article.get_by_role("heading", name=ACTION, exact=True)
    expect(heading).to_be_focused()
    steps = article.get_by_role("region", name="Common tasks")
    for label in (NUMBER_LABEL, REVIEW, "Closes", "Continues", "Reason", CONFIRM):
        expect(steps.get_by_text(label, exact=True)).to_be_visible()
    heading.press("Escape")
    expect(panel).to_be_hidden()
    expect(help_button).to_be_focused()


def open_action(page, more):
    more.press("ArrowDown")
    page.get_by_role("link", name=ACTION, exact=True).press("Enter")


@pytest.mark.parametrize(
    ("size", "theme"),
    [
        pytest.param(SIZES[2], "light", id="desktop-light"),
        pytest.param(SIZES[0], "dark", id="phone-dark"),
    ],
)
def test_review_close_and_follow_a_duplicate(page: Page, size, theme, pytestconfig, settings):
    """Optionally save all six width and theme combinations with --screenshots-dir."""
    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
    Lab.objects.create(name="Example Reference Laboratory")
    secret = secrets.token_urlsafe(18)
    client = Client.objects.create(name="Example Dispatch Office")
    staff = make_user("desk-agent", secret, "client_services")
    reader = make_user("dispatch-account", secret, client=client)
    PortalAccess.objects.create(user=reader, client=client, whole_organization=True)
    group = RequestCategory.objects.create(key="logistics", name="Logistics")
    category = RequestCategory.objects.create(
        key="collections", name="Collections", parent=group, client_may_raise=True
    )
    source = create_request_with_files(
        actor=reader,
        category=category,
        subject="Collection for the return box",
        channel="portal",
        first_entry_kind="reply",
        first_entry_body=SOURCE_MESSAGE,
        files=[inspect_bytes("delivery-note.txt", ATTACHMENT_CONTENT)],
    )
    continuing = create_request(
        actor=staff,
        client=client,
        category=category,
        subject="Arrange pickup of an empty return box",
        channel="phone",
        first_entry_kind="reply",
        first_entry_body=CONTINUING_MESSAGE,
    )

    shots = pytestconfig.getoption("--screenshots-dir")
    directory = Path(shots) if shots and theme == "light" else None
    page.set_viewport_size(size)
    page.emulate_media(color_scheme=theme)
    sign_in(page, staff.username, secret)
    staff_source_url = reverse("desk:request-detail", args=[source.pk])
    page.goto(staff_source_url)
    more = page.get_by_role("button", name="More", exact=True)
    open_action(page, more)
    dialog = page.get_by_role("dialog", name=ACTION, exact=True)
    number = field(dialog, NUMBER_LABEL)
    expect(number).to_be_focused()
    capture(page, directory, "lookup", size, theme, dialog)
    check_help(page, dialog)

    cancel = dialog.get_by_role("link", name="Cancel", exact=True)
    cancel.press("Enter")
    expect(dialog).to_be_hidden()
    expect(more).to_be_focused()
    expect(page).to_have_url(staff_source_url)
    open_action(page, more)
    expect(number).to_be_focused()
    number.fill(continuing.number[:-1])
    review = dialog.get_by_role("button", name=REVIEW, exact=True)
    review.press("Enter")
    expect(number).to_have_attribute("aria-invalid", "true")
    expect(number).to_be_focused()
    expect(dialog.get_by_text("That ticket is unavailable.", exact=False).first).to_be_visible()
    number.fill(continuing.number)
    page.keyboard.press("Tab")
    expect(cancel).to_be_focused()
    page.keyboard.press("Tab")
    expect(review).to_be_focused()
    page.keyboard.press("Enter")

    confirm = dialog.get_by_role("button", name=CONFIRM, exact=True)
    expect(confirm).to_be_visible()
    expect(dialog.get_by_role("heading", name=ACTION, exact=True)).to_be_focused()
    for label, ticket in (("Closes", source), ("Continues", continuing)):
        value = (
            dialog.locator("dt")
            .filter(has_text=re.compile(f"^{label}$"))
            .locator("xpath=following-sibling::dd")
        )
        expect(value).to_contain_text(ticket.number)
        expect(value).to_contain_text(ticket.subject)
    source.refresh_from_db()
    assert source.status == Status.OPEN and source.duplicate_of_id is None
    capture(page, directory, "review", size, theme, dialog)

    reason = field(dialog, "Reason")
    confirm.press("Enter")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    reason.fill("Both callers asked for collection of the same return box.")
    confirm.press("Enter")
    expect(dialog).to_be_hidden()
    closure = page.get_by_role("status").filter(has=page.get_by_text(CLOSED, exact=True))
    expect(closure).to_be_visible()
    source.refresh_from_db()
    continuing.refresh_from_db()
    assert source.status == Status.CLOSED and source.duplicate_of_id == continuing.pk
    assert continuing.status == Status.OPEN
    capture(page, directory, "staff-closed", size, theme)

    closure.get_by_role("link", name=continuing.number, exact=True).press("Enter")
    expect(page).to_have_url(reverse("desk:request-detail", args=[continuing.pk]))
    details = page.get_by_role("region", name="Ticket details", exact=True)
    expect(details.get_by_text("Duplicates", exact=True)).to_be_visible()
    expect(page.get_by_text(SOURCE_MESSAGE, exact=True)).to_have_count(0)
    details.get_by_role("link", name=source.number, exact=True).press("Enter")
    expect(page).to_have_url(staff_source_url)
    expect(page.get_by_text(SOURCE_MESSAGE, exact=True)).to_be_visible()

    sign_out(page, who=r"^(E2E desk-agent|Account)$")
    portal_source_url = reverse("portal:request-detail", args=[source.number])
    page.goto(portal_source_url)
    expect(page.get_by_role("heading", name="Sign in", exact=True)).to_be_visible()
    sign_in(page, reader.username, secret, visit=False)
    expect(page).to_have_url(portal_source_url)
    expect(closure).to_be_visible()
    capture(page, directory, "portal-closed", size, theme)

    closure.get_by_role("link", name=continuing.number, exact=True).press("Enter")
    expect(page).to_have_url(reverse("portal:request-detail", args=[continuing.number]))
    expect(page.get_by_text(CONTINUING_MESSAGE, exact=True)).to_be_visible()
    expect(page.get_by_text(SOURCE_MESSAGE, exact=True)).to_have_count(0)
    file_link = page.get_by_role("link", name="delivery-note.txt (download)", exact=True)
    expect(file_link).to_have_count(0)
    details = page.get_by_role("region", name="Details", exact=True)
    expect(details.get_by_text("Duplicates", exact=True)).to_be_visible()
    details.get_by_role("link", name=source.number, exact=True).press("Enter")
    expect(page).to_have_url(portal_source_url)
    expect(page.get_by_text(SOURCE_MESSAGE, exact=True)).to_be_visible()
    with page.expect_download() as download:
        file_link.press("Enter")
    assert download.value.path().read_bytes() == ATTACHMENT_CONTENT
    assert not page.console_errors
