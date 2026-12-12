"""Schedule a full review from the Reviews tab on a phone and desktop."""

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from helpers import field, make_user, sign_in
from playwright.sync_api import expect

from accounts.roles import REVIEW_CAPABILITY
from audit_review.models import AccessReviewSchedule

pytestmark = pytest.mark.django_db(transaction=True)


def test_schedule_access_review(page, view):
    password = "Synthetic-only-1329"
    reviewer = make_user("access-reviewer", password, "technical")
    reviewer.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename=REVIEW_CAPABILITY)
    )
    sign_in(page, reviewer.username, password)
    page.goto(reverse("access_review:reviews"))
    for width in [360, 430] if view.phone else [1280]:
        page.set_viewport_size({"width": width, "height": 860})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.get_by_role("link", name="Portal review schedule").press("Enter")
        dialog = page.get_by_role("dialog", name="Portal review schedule")
        expect(dialog).to_contain_text("every organization")
        expect(field(dialog, "First review due")).to_be_focused()
        assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(page.get_by_role("link", name="Portal review schedule")).to_be_focused()

    page.get_by_role("link", name="Staff review schedule").press("Enter")
    dialog = page.get_by_role("dialog", name="Staff review schedule")
    field(dialog, "First review due").fill("2026-08-15")
    field(dialog, "Review every").fill("40")
    field(dialog, "Reason").fill("Schedule staff reviews")
    dialog.get_by_role("button", name="Save schedule").press("Enter")
    expect(page.locator("main")).to_contain_text("15 August 2026")
    assert AccessReviewSchedule.objects.get().interval_days == 40
    page.get_by_role("button", name="Help", exact=True).click()
    help_panel = page.get_by_role("dialog", name="Page documentation")
    expect(help_panel).to_contain_text("Staff review schedule")
    help_panel.get_by_role("button", name="Close documentation").click()
    page.goto(reverse("access_review:review-schedule", args=["staff"]))
    dialog.get_by_role("button", name="Help", exact=True).click()
    expect(help_panel).to_contain_text("First review due")
    assert not page.console_errors
