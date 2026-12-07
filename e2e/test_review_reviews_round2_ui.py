"""Round-two browser checks of the dates, review explanations and signed entries staff see."""

from calendar import isleap
from datetime import date

import pytest
from django.urls import reverse
from helpers import field
from playwright.sync_api import expect

from accounts.models import User
from documents import services
from documents.models import Document, Review, ReviewOutcome

pytestmark = pytest.mark.django_db(transaction=True)


def period(document, months):
    document.refresh_from_db()
    services.set_review_period(
        actor=User.objects.get(username="demo_supervisor"),
        document=document,
        review_months=months,
        expected_revision=document.revision,
        reason="Synthetic local policy.",
    )


def form_value(form, label):
    return form.get_by_text(label, exact=True).locator("xpath=following-sibling::dd")


def assert_fits(box):
    dimensions = box.evaluate("el => [el.scrollWidth, el.clientWidth]")
    assert dimensions[0] <= dimensions[1] + 1, f"{dimensions[0]}px content in {dimensions[1]}px"


def test_signed_review_explains_and_clears_a_dateless_revision(
    page, view, demo, sign_in_as, monkeypatch
):
    document = Document.objects.get(number="FRM-SR-004")
    version = document.versions.get(label="1")
    period(document, None)
    technician = User.objects.get(username="demo_technical")
    token = version.sha256 * 30
    services.review_version(
        actor=technician,
        document=document,
        version_id=version.pk,
        outcome=ReviewOutcome.REVISION_NEEDED,
        note=f"{token}\nCheck this synthetic record before use.",
        expected_revision=Document.objects.get(pk=document.pk).revision,
    )
    sign_in_as("technical")
    detail = reverse("documents:detail", args=[document.pk])
    page.goto(detail)
    notice = page.locator(".alert").filter(has_text="found a revision needed")
    reviews = page.get_by_role("table", name="Reviews")
    expect(notice).to_contain_text(token)
    expect(reviews).to_contain_text(token)
    for width in (view.viewport["width"], 1280, 1440):
        page.set_viewport_size({"width": width, "height": view.viewport["height"]})
        assert_fits(page.locator("html"))
        assert_fits(notice)
        assert_fits(reviews.locator(".."))
    page.set_viewport_size(view.viewport)

    panel = page.get_by_role("region", name="Periodic review")
    panel.get_by_role("link", name="Review version 1").click()
    dialog = page.locator("#vr-form-dialog")
    expect(form_value(dialog, "Next review")).to_have_text("Revision needed")
    guidance = dialog.get_by_role("group", name="Your review").locator("p.vr-form-note")
    expect(guidance).to_contain_text("no next review falls due")
    expect(guidance).to_contain_text("a later review of this version finds no change needed")
    dialog.locator("[data-vr-documentation-toggle]").click()
    help_panel = page.locator("#vr-documentation")
    expect(help_panel).to_contain_text(
        "Revision needed alone when a revision is needed, otherwise a dash"
    )
    help_panel.get_by_role("button", name="Close documentation").click()

    dialog.get_by_label("No change needed", exact=True).check()
    field(dialog, "Your password").fill(demo.password)
    dialog.get_by_role("button", name="Sign review").click()
    expect(dialog).to_be_hidden()
    expect(notice).to_have_count(0)
    expect(reviews).to_contain_text(token)
    panel.get_by_role("link", name="Review version 1").click()
    expect(form_value(dialog, "Next review")).to_have_text("—")

    # The concrete prediction changes after the end of a leap-year month even when
    # the form is left open and the signed document is unchanged.
    period(document, 1)
    first_year = services.laboratory_today().year + 1
    year = next(year for year in range(first_year, first_year + 9) if isleap(year))
    monkeypatch.setattr(services, "laboratory_today", lambda: date(year, 1, 31))
    page.goto(detail)
    panel.get_by_role("link", name="Review version 1").click()
    expect(guidance).to_contain_text(f"on {year}-02-29 if you sign today")
    expect(guidance).to_contain_text("a later review of this version finds no change needed")
    monkeypatch.setattr(services, "laboratory_today", lambda: date(year, 2, 1))
    dialog.get_by_label("No change needed", exact=True).check()
    field(dialog, "Your password").fill(demo.password)
    dialog.get_by_role("button", name="Sign review").click()
    expect(dialog).to_be_hidden()
    expect(form_value(panel, "Next review")).to_contain_text(f"{year}-03-01")
    assert Review.objects.filter(version=version).latest("pk").reviewed_on == date(year, 2, 1)
    assert not page.console_errors


def test_review_table_fits_when_the_signature_uses_the_signers_account_name(page, sign_in_as):
    document = Document.objects.get(number="FRM-SR-004")
    technician = User.objects.get(username="demo_technical")
    technician.username = "QualityRecordsReviewerForTheSyntheticExampleLaboratorySecondShift"
    technician.first_name = technician.last_name = ""
    technician.save(update_fields=["username", "first_name", "last_name"])
    services.review_version(
        actor=technician,
        document=document,
        version_id=document.versions.get(label="1").pk,
        outcome=ReviewOutcome.NO_CHANGE,
        note="Checked.",
        expected_revision=document.revision,
    )
    sign_in_as("supervisor")
    page.set_viewport_size({"width": 1280, "height": 860})
    page.goto(reverse("documents:detail", args=[document.pk]))
    reviews = page.get_by_role("table", name="Reviews")
    expect(reviews).to_contain_text(technician.username)
    assert_fits(page.locator("html"))
    assert_fits(reviews.locator(".."))
