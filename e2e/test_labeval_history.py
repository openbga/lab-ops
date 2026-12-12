"""Sign a software review, read the portable evidence and retire the system."""

import secrets
from zipfile import ZipFile

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, make_user, sign_in
from playwright.sync_api import Page, expect
from signing_helpers import fill_signature

from labeval.tests.history_setup import released

pytestmark = pytest.mark.django_db(transaction=True)


def test_software_history(page: Page, view: View):
    password = secrets.token_urlsafe(24)
    actor = make_user("review_owner", password, "supervisor")
    system = released(actor)
    sign_in(page, actor.username, password)
    page.goto(reverse("labeval:system-detail", args=[system.pk]))
    page.get_by_role("link", name="Changes and reviews").first.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    page.get_by_role("link", name="Set review interval").click()
    field(dialog, "Review interval").fill("6")
    field(dialog, "Reason").fill("Routine schedule")
    dialog.get_by_role("button", name="Save interval").click()
    expect(page.get_by_text("Review interval saved.", exact=True)).to_be_visible()
    page.goto(reverse("labeval:review-list") + "?mine=1")
    page.get_by_role("link", name="Calendar export").click()
    page.get_by_role("link", name="Record change").first.press("Enter")
    field(dialog, "What is changing").fill("Toolbar moved")
    dialog.get_by_role("button", name="Record change").click()
    expect(field(dialog, "Effect on use")).to_be_focused()
    field(dialog, "Effect on use").fill("Calendar unchanged")
    field(dialog, "Reason").fill("Check the next printed calendar.")
    dialog.get_by_role("button", name="Record change").click()
    page.get_by_role("link", name="No validation needed").click()
    field(dialog, "Reason").fill("Toolbar unused")
    dialog.get_by_role("button", name="Record decision").click()
    expect(page.get_by_text("Decision recorded.", exact=True)).to_be_visible()
    for width in [360, 430] if view.phone else [1280]:
        page.set_viewport_size({"width": width, "height": 850})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("link", name="Sign review").click()
    expect(dialog.get_by_text("Changes since the last signature", exact=True)).to_be_visible()
    expect(dialog.get_by_text("Toolbar unused", exact=False).first).to_be_visible()
    expect(dialog.get_by_text("Preview clipped", exact=False).first).to_be_visible()
    field(dialog, "Conclusion").fill("Continue printing the calendar")
    fill_signature(page, actor.username, password)
    dialog.get_by_role("button", name="Sign review").click()
    expect(page.get_by_text("Review signed.", exact=True)).to_be_visible()
    expect(page.get_by_text("Continue printing the calendar", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.goto(reverse("labeval:history", args=[system.pk]))
    page.get_by_role("link", name="Record history").click()
    page.get_by_role("button", name="Compare", exact=True).click()
    expect(page.get_by_role("heading", name="Revision comparison")).to_be_visible()
    expect(page.get_by_role("row").filter(has_text="Conclusion").first).to_contain_text(
        "Continue printing the calendar"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.goto(reverse("labeval:history", args=[system.pk]))
    with page.expect_download() as pending:
        page.get_by_role("link", name="Download ZIP").click()
    with ZipFile(pending.value.path()) as bundle:
        assert b"Weekly calendar" in bundle.read("report.html")
    page.get_by_role("link", name="Retire system").click()
    field(dialog, "Reason").fill("Calendar replaced")
    field(dialog, "Records location").fill("Calendar archive")
    dialog.get_by_role("button", name="Retire system").click()
    expect(page.get_by_text("Calendar archive", exact=True)).to_be_visible()
    page.get_by_role("link", name="Changes and reviews").first.click()
    expect(page.get_by_role("link", name="Record change")).to_have_count(0)
    expect(page.get_by_role("link", name="Download ZIP")).to_be_visible()
    assert not page.console_errors


def test_assess_supplier_change(page: Page, view: View):
    from labeval import history

    password = secrets.token_urlsafe(24)
    actor = make_user("review_change", password, "supervisor")
    system = released(actor)
    history.add_change(
        actor=actor,
        pk=system.pk,
        revision=system.revision,
        changes="New calendar layout",
        effect="Columns reordered",
        reason="Verify that the print columns are still readable.",
        supplier_release=True,
    )
    sign_in(page, actor.username, password)
    page.goto(reverse("labeval:history", args=[system.pk]))
    page.get_by_role("button", name="Help", exact=True).first.click()
    drawer = page.get_by_role("dialog", name="Page documentation")
    expect(drawer.get_by_text("Assess a change", exact=True)).to_be_visible()
    drawer.get_by_role("button", name="Close documentation").click()
    page.get_by_role("link", name="Start validation", exact=True).press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(field(dialog, "Version")).to_have_value("2.0")
    field(dialog, "Version").fill("3.0")
    field(dialog, "Reason").fill("Check print layout")
    dialog.get_by_role("button", name="Start validation").click()
    expect(page.get_by_text("Testing waits for approval", exact=True)).to_be_visible()
    expect(page.get_by_text("Includes weekends", exact=True)).to_be_visible()
    assert not page.console_errors
