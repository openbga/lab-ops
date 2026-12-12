"""Round-one acceptance checks using the synthetic demonstration and the ordinary staff UI."""

import re

import pytest
from django.contrib.auth.models import Permission
from helpers import field, pick
from playwright.sync_api import expect
from signing_helpers import fill_signature

from accounts.models import User
from documents import services
from documents.models import Document, ReviewOutcome, Version

pytestmark = pytest.mark.django_db(transaction=True)


def assert_fits(page):
    page.wait_for_load_state("networkidle")
    assert page.evaluate("document.scrollingElement.scrollWidth <= innerWidth")


def reference(page, scope, article_id, instruction):
    scope.locator("[data-vr-documentation-toggle]").first.click()
    panel = page.locator("#vr-documentation")
    expect(panel).to_be_visible()
    article = panel.locator("[data-vr-documentation-id]")
    expect(article).to_have_attribute("data-vr-documentation-id", article_id)
    expect(article).to_contain_text(instruction)
    panel.get_by_role("button", name="Close documentation").click()
    expect(panel).to_be_hidden()


def test_find_set_and_sign_with_contextual_help(page, demo, sign_in_as, view):
    supervisor = User.objects.get(username="demo_supervisor")
    supervisor.user_permissions.add(Permission.objects.get(codename="approve_forms"))
    sign_in_as("supervisor")
    page.goto("/documents/")
    reference(page, page.locator(".vr-topbar"), "documents-list", "Find documents due for review")
    if view.phone:
        page.get_by_role("button", name="Filter and sort").click()
    pick(field(page, "Show"), label="Review due")
    page.get_by_role("button", name="Apply", exact=True).click()
    results = page.get_by_role("table", name="Controlled documents")
    expect(results.locator("tbody tr")).to_have_count(2)
    expect(results.get_by_role("row").filter(has_text="FRM-SR-004")).to_contain_text("Overdue")
    assert_fits(page)
    results.get_by_role("link", name="FRM-SR-004").click()
    reference(
        page,
        page.locator(".vr-topbar"),
        "documents-detail",
        "Keep the document under periodic review",
    )
    panel = page.get_by_role("region", name="Periodic review")
    panel.get_by_role("link", name="Set review period").click()
    dialog = page.locator("#vr-form-dialog")
    reference(page, dialog, "documents-review-period", "Stop reviewing the document periodically")
    reason = "Synthetic policy change after the annual staff meeting."
    field(dialog, "Review period, in months").fill("12")
    field(dialog, "Reason").fill(reason)
    assert_fits(page)
    dialog.get_by_role("button", name="Save review period").click()
    expect(dialog).to_be_hidden()
    expect(panel).to_contain_text("Every 12 months")
    history = page.get_by_role("region", name="History")
    expect(history).to_contain_text(reason)

    panel.get_by_role("link", name="Review version 1").click()
    reference(page, dialog, "documents-version-review", "Review the version in effect")
    expect(dialog.get_by_role("link", name="download version 1")).to_be_visible()
    dialog.get_by_label("Revision needed", exact=True).check()
    fill_signature(dialog, "demo_supervisor", demo.password)
    field(dialog, "Reason").fill("Record the periodic review of this version.")
    dialog.get_by_role("button", name="Sign review").click()
    expect(field(dialog, "Note")).to_be_focused()
    expect(dialog.get_by_text("Say what needs to change.", exact=True)).to_be_visible()
    expect(field(dialog, "Your password")).to_have_value("")
    note = "Synthetic review. Update the form heading before its next printing."
    field(dialog, "Note").fill(note)
    fill_signature(dialog, "demo_supervisor", demo.password)
    assert_fits(page)
    field(dialog, "Reason").fill("Record the periodic review of this version.")
    dialog.get_by_role("button", name="Sign review").click()
    expect(dialog).to_be_hidden()
    reviews = panel.get_by_role("table", name="Reviews")
    expect(reviews).to_contain_text(note)
    if view.phone:
        expect(reviews.locator("td[data-vr-label='Note']")).to_contain_text(note)
    expect(history).to_contain_text("Version 1, revision needed")
    expect(history).not_to_contain_text(note)
    assert_fits(page)
    assert not page.console_errors


@pytest.mark.parametrize("clear_period", [False, True], ids=["with-period", "without-period"])
def test_revision_explanation_accounts_for_a_later_review(page, demo, sign_in_as, clear_period):
    document = Document.objects.get(number="SOP-CHEM-012")
    if clear_period:
        services.set_review_period(
            actor=User.objects.get(username="demo_supervisor"),
            document=document,
            review_months=None,
            reason="Synthetic switch to ad hoc reviews.",
            expected_revision=document.revision,
        )
    sign_in_as("technical")
    page.goto(f"/documents/{document.pk}/")
    notice = page.locator(".alert").filter(has_text="found a revision needed")
    expect(notice).to_be_visible()
    page.get_by_role("link", name="Review version 1", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    guidance = (
        dialog.get_by_role("group", name="Your review").locator("p.vr-form-note").inner_text()
    )
    dialog.get_by_label("No change needed", exact=True).check()
    fill_signature(dialog, "demo_technical", demo.password)
    field(dialog, "Reason").fill("Record the periodic review of this version.")
    dialog.get_by_role("button", name="Sign review").click()
    expect(dialog).to_be_hidden()
    expect(notice).to_have_count(0)
    expect(page.get_by_role("region", name="Version in effect")).to_contain_text("First issue.")
    assert re.search(r"(later|another|subsequent|again).*no change", guidance, re.I), guidance


def test_review_table_fits_its_card_with_a_document_checksum(page, sign_in_as):
    document = Document.objects.get(number="POL-PRIV-001")
    version = Version.objects.get(document=document, label="2")
    services.review_version(
        actor=User.objects.get(username="demo_technical"),
        document=document,
        version_id=version.pk,
        outcome=ReviewOutcome.REVISION_NEEDED,
        note=f"Synthetic verification of file {version.sha256}",
        expected_revision=document.revision,
        reason="Complete the periodic document review.",
    )
    sign_in_as("technical")
    page.goto(f"/documents/{document.pk}/")
    reviews = page.get_by_role("table", name="Reviews")
    expect(reviews).to_contain_text(version.sha256)
    notice = page.locator(".alert").filter(has_text="found a revision needed")
    expect(notice).to_contain_text(version.sha256)
    for width in (390, 1366, 1440, 1280):
        page.set_viewport_size({"width": width, "height": 860})
        assert_fits(page)
        box = reviews.locator("..").evaluate("el => [el.scrollWidth, el.clientWidth]")
        assert box[0] <= box[1] + 1, f"{width}px viewport: {box[0]}px table in {box[1]}px card"


@pytest.mark.parametrize(
    ("role", "action", "label"),
    [
        ("supervisor", "Set review period", "Next review now"),
        ("technical", "Review version 1", "Next review"),
    ],
)
def test_no_period_due_date_matches_the_field_reference(page, sign_in_as, role, action, label):
    document = Document.objects.get(number="SOP-CHEM-012")
    services.set_review_period(
        actor=User.objects.get(username="demo_supervisor"),
        document=document,
        review_months=None,
        reason="Synthetic switch to ad hoc reviews.",
        expected_revision=document.revision,
    )
    sign_in_as(role)
    page.goto(f"/documents/{document.pk}/")
    page.get_by_role("link", name=action, exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    actual = dialog.get_by_text(label, exact=True).locator("..").locator("dd")
    expect(actual).to_contain_text("Revision needed")
    displayed = actual.inner_text().strip()
    dialog.locator("[data-vr-documentation-toggle]").click()
    reference_label = page.locator("#vr-documentation dt").filter(has_text=re.compile(f"^{label}$"))
    description = reference_label.locator("..").locator("dd").text_content()
    if "—" not in displayed:
        claim = re.search(
            r"(?:or )?a dash (?:without a review period|when there is no period)[^.]*",
            description,
            re.I,
        )
        assert not claim, f"Field shows {displayed!r}. Help says {claim.group()!r}."
