"""A laboratory limits use after an exception. Each signer reviews the same record."""

import secrets

import pytest
from conftest import View
from helpers import field, make_user, pick, sign_in, sign_out
from playwright.sync_api import Page, expect
from signing_helpers import fill_signature

pytestmark = pytest.mark.django_db(transaction=True)


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator("#vr-form-dialog .modal-body:visible, .vr-table-wrap:visible").evaluate_all(
        "nodes => nodes.every(el => el.scrollWidth <= el.clientWidth)"
    )


def test_exceptions_and_release(page: Page, view: View):
    from django.contrib.auth.models import Permission
    from django.urls import reverse

    from accounts.roles import SOFTWARE_RELEASE_CAPABILITY
    from labeval import testing
    from labeval.tests.testing_setup import approved

    password = secrets.token_urlsafe(24)
    owner = make_user("release_owner", password, "supervisor")
    quality = make_user("release_quality", password, "technical")
    quality.user_permissions.add(Permission.objects.get(codename=SOFTWARE_RELEASE_CAPABILITY))
    plan = approved(owner)
    system = plan.version.system
    keys = dict(actor=owner, pk=system.pk, version_pk=plan.version_id, plan_pk=plan.pk)
    system.refresh_from_db()
    test = testing.add_test(
        **keys,
        revision=system.revision,
        title="Full week",
        kind="exploratory",
        scope="Print a week",
        requirements=list(plan.requirements.all()),
        reason="Check the printable duties across all seven days.",
    )
    system.refresh_from_db()
    failed = testing.record_run(
        **keys,
        revision=system.revision,
        test_pk=test.pk,
        actual="Five days",
        passed=False,
        reason="Record the missing weekends in the first check.",
    )
    url = reverse("labeval:release-detail", args=[system.pk, plan.version_id])
    page.set_viewport_size({"width": 360 if view.phone else 1280, "height": 800})
    sign_in(page, owner.username, password)
    page.goto(url)
    dialog = page.locator("#vr-form-dialog")
    expect(page.get_by_role("table", name="Coverage by approved plan")).to_contain_text(
        "No exception recorded"
    )
    fits(page)

    page.locator("[data-vr-documentation-toggle]").first.click()
    guide = page.locator("#vr-documentation")
    expect(guide).to_contain_text("Deal with a failed run")
    page.get_by_role("button", name="Close documentation").click()
    expect(guide).to_be_hidden()
    page.get_by_role("link", name="Add exception").first.click()
    pick(field(dialog, "Failed run"), str(failed.pk))
    field(dialog, "What happened").fill("Weekend columns omitted")
    dialog.get_by_role("button", name="Add exception").click()
    expect(field(dialog, "Effect on use")).to_be_focused()
    expect(field(dialog, "What happened")).to_have_value("Weekend columns omitted")
    field(dialog, "Effect on use").fill("Weekend schedules unavailable")
    field(dialog, "Reason").fill("Track the missing columns through the release decision.")
    dialog.get_by_role("button", name="Add exception").click()
    expect(page.get_by_text("Exception recorded.")).to_be_visible()

    page.get_by_role("link", name="Resolve exception").first.click()
    pick(field(dialog, "Resolution"), "accepted")
    field(dialog, "Reason for acceptance").fill("Only prints working days")
    field(dialog, "Limits on use").fill("Weekdays only")
    fits(page)
    dialog.get_by_role("button", name="Resolve exception").click()
    expect(page.get_by_text("Exception resolved.")).to_be_visible()
    page.get_by_role("link", name="Add readiness item").first.click()
    field(dialog, "Readiness item").fill("Team briefed?")
    field(dialog, "Reason").fill("Staff must know the weekday limit.")
    field(dialog, "Readiness item").press("Enter")
    expect(page.get_by_text("Readiness item added.")).to_be_visible()
    page.get_by_role("link", name="Record answer").first.click()
    field(dialog, "Answer").fill("All five staff attended")
    field(dialog, "Reason").fill("Confirm the briefing before approving weekday use.")
    dialog.get_by_role("button", name="Record answer").click()
    expect(page.get_by_text("Readiness answer recorded.")).to_be_visible()
    fits(page)
    # At phone widths each table cell uses a horizontal label/value pair.
    # The resolution, note, limits and signer must remain on the same side of it.
    assert page.locator('table[aria-label="Exceptions"] td:last-child').evaluate(
        "el => getComputedStyle(el).display !== 'flex' || el.childElementCount === 1"
    )
    page.get_by_role("link", name="Sign decision").first.click()
    expect(dialog.get_by_text("Weekend columns omitted", exact=True).first).to_be_visible()
    expect(dialog.get_by_text("All five staff attended", exact=True).first).to_be_visible()
    dialog.get_by_label("Approved with limits").check()
    field(dialog, "Reason for the decision").fill("Ready for weekday use")
    field(dialog, "Limits on use").fill("Weekdays only")
    fill_signature(page, owner.username, password)
    fits(page)
    dialog.get_by_role("button", name="Sign decision").click()
    expect(page.get_by_text("Awaiting signature", exact=True)).to_be_visible()
    sign_out(page, who=r"^(E2E |Account)")
    sign_in(page, quality.username, password)
    page.goto(url)
    expect(page.get_by_role("link", name="Add exception")).to_have_count(0)
    page.get_by_role("link", name="Confirm decision").first.click()
    expect(dialog.get_by_text("Ready for weekday use", exact=True)).to_be_visible()
    expect(dialog.get_by_text("Weekdays only", exact=True)).to_be_visible()
    expect(dialog.get_by_text("Changes since the last signature", exact=True)).to_be_visible()
    expect(dialog.get_by_text("No recorded changes to review", exact=True)).to_be_visible()
    fill_signature(page, quality.username, password)
    field(dialog, "Your password").press("Enter")
    expect(page.get_by_text("Decision signed by both roles. Approved with limits.")).to_be_visible()
    expect(page.get_by_role("link", name="Confirm decision")).to_have_count(0)
    if view.phone:
        page.set_viewport_size({"width": 430, "height": 880})
    fits(page)
    assert not page.console_errors
