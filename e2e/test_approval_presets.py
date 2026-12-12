"""The preset loader explains how dormant tracking workflows become active."""

import pytest
from django.urls import reverse
from playwright.sync_api import expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_admin_can_find_dormant_tracking_workflows(page, view, sign_in_as):
    from request_forms.models import RequestTemplate

    page.set_viewport_size(
        {"width": (360 if view.theme == "light" else 430) if view.phone else 1280, "height": 880}
    )
    sign_in_as("admin")
    page.goto(reverse("request_forms:preset-load"))
    expect(
        page.get_by_role("region", name="What each preset adds")
        .get_by_role("cell")
        .filter(has_text="Report amendment or reissue status")
    ).to_be_visible()
    expect(page.get_by_text("New tracking forms include approval steps")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("[data-vr-documentation-toggle]").first.click()
    expect(page.locator("#vr-documentation")).to_contain_text("Set up approvals on a tracking form")
    page.get_by_role("button", name="Close documentation").click()

    report = RequestTemplate.objects.get(key="report-amendment-status")
    page.goto(reverse("request_forms:template-detail", kwargs={"pk": report.pk}))
    steps = page.get_by_role("region", name="Approval steps")
    expect(steps.get_by_text("Dormant", exact=True)).to_have_count(2)
    expect(steps.get_by_text("Choose approvers to use this step.")).to_have_count(2)
    tasks = page.get_by_role("region", name="Form tasks")
    expect(tasks.get_by_text("After final approval", exact=True)).to_be_visible()
    assert page.console_errors == []
