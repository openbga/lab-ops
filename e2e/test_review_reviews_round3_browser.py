"""The review table with real signed history, and period-form retirement in the browser."""

from calendar import isleap
from datetime import datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, sign_in
from playwright.sync_api import expect
from signing_helpers import fill_signature

from accounts.models import SignInEvent, User
from core.models import AuditEvent
from documents import services
from documents.models import Document, Review, ReviewOutcome
from documents.seed import _on

pytestmark = pytest.mark.django_db(transaction=True)


def assert_fits(locator, *, width, role):
    content, available = locator.evaluate("el => [el.scrollWidth, el.clientWidth]")
    assert content <= available + 1, f"{role} at {width}px: {content}px content in {available}px"


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_current_and_archived_reviews_wrap_long_signed_names_and_notes(page, demo, theme):
    document = Document.objects.get(number="POL-PRIV-001")
    old, current = document.versions.order_by("effective_from")
    signer = User.objects.get(username="demo_technical")
    signer.first_name = "Reviewer" * 18
    signer.last_name = "Quality" * 21
    signer.save(update_fields=["first_name", "last_name"])
    old_name = signer.get_full_name()
    old_note = "Archived reference " + old.sha256 * 30
    with _on(old.retired_on - timedelta(days=1)):
        services.review_version(
            actor=signer,
            document=document,
            version_id=old.pk,
            outcome=ReviewOutcome.NO_CHANGE,
            note=old_note,
            expected_revision=document.revision,
            reason="Complete the periodic document review.",
        )

    signer.first_name = signer.last_name = ""
    signer.username = "reviewer" * 18
    signer.save(update_fields=["username", "first_name", "last_name"])
    current_note = "Current reference " + current.sha256 * 30
    document.refresh_from_db()
    services.review_version(
        actor=signer,
        document=document,
        version_id=current.pk,
        outcome=ReviewOutcome.REVISION_NEEDED,
        note=current_note,
        expected_revision=document.revision,
        reason="Complete the periodic document review.",
    )

    for role in ("supervisor", "client_services"):
        page.context.clear_cookies()
        page.emulate_media(color_scheme=theme)
        sign_in(page, f"demo_{role}", demo.password)
        page.goto(reverse("documents:detail", args=[document.pk]))
        table = page.get_by_role("table", name="Reviews")
        current_row = table.locator("tbody tr").filter(has_text=current_note)
        old_row = table.locator("tbody tr").filter(has_text=old_note)
        expect(current_row).to_contain_text(signer.username)
        if role == "supervisor":
            expect(old_row).to_contain_text(old_name)
        else:
            expect(old_row).to_have_count(0)
            expect(table).not_to_contain_text(old_name)
        for width in (390, 1280, 1366, 1440):
            page.set_viewport_size({"width": width, "height": 860})
            expect(current_row).to_be_visible()
            assert_fits(page.locator("html"), width=width, role=role)
            assert_fits(table.locator(".."), width=width, role=role)
            signed_rows = [(current_row, signer.username)]
            if role == "supervisor":
                signed_rows.append((old_row, old_name))
            for row, signed_name in signed_rows:
                cell = row.get_by_role("cell").filter(has_text=f"by {signed_name}")
                expect(cell).to_be_visible()
                assert_fits(cell, width=width, role=role)
    assert not page.console_errors


def test_open_period_dialog_keeps_typed_values_and_removes_submit_after_retirement(page, demo):
    doc = Document.objects.get(number="FRM-SR-004")
    before = AuditEvent.objects.filter(action="document.review_period_set").count()
    sign_in(page, "demo_supervisor", demo.password)
    detail = reverse("documents:detail", args=[doc.pk])
    page.goto(detail)
    page.get_by_role("link", name="Set review period", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    field(dialog, "Review period, in months").fill("3")
    reason = "Synthetic schedule check."
    field(dialog, "Reason").fill(reason)

    other = page.context.new_page()
    try:
        other.goto(reverse("documents:retire", args=[doc.pk]))
        field(other, "Reason").fill("Synthetic replacement procedure.")
        other.get_by_role("button", name="Retire document", exact=True).click()
        expect(other).to_have_url(other.url.split(detail)[0] + detail)
        doc.refresh_from_db()
        assert doc.retired_on == services.laboratory_today()
    finally:
        other.close()

    dialog.get_by_role("button", name="Save review period", exact=True).click()
    expect(dialog.get_by_text(services.PERIOD_RETIRED, exact=True).first).to_be_visible()
    expect(field(dialog, "Review period, in months")).to_have_value("3")
    expect(field(dialog, "Reason")).to_have_value(reason)
    expect(dialog.get_by_role("button", name="Save review period")).to_have_count(0)
    assert AuditEvent.objects.filter(action="document.review_period_set").count() == before
    assert not page.console_errors


def test_review_dialog_keeps_the_decision_after_a_name_correction(page, demo):
    document = Document.objects.get(number="FRM-SR-004")
    version = document.versions.get(label="1")
    signer = User.objects.get(username="demo_technical")
    sign_in(page, signer.username, demo.password)
    page.goto(reverse("documents:detail", args=[document.pk]))
    panel = page.get_by_role("region", name="Periodic review")
    panel.get_by_role("link", name="Review version 1").click()
    dialog = page.locator("#vr-form-dialog")
    answer = dialog.get_by_label("Revision needed", exact=True)
    answer.check()
    note = "Clarify the example on page two."
    field(dialog, "Note").fill(note)
    fill_signature(dialog, signer.username, "synthetic typo")
    who = dialog.get_by_role("group", name="Sign-off")
    expect(who).to_contain_text(signer.get_full_name())
    signer.first_name = "Renée"
    signer.save(update_fields=["first_name"])
    failed_attempts = SignInEvent.objects.filter(kind=SignInEvent.Kind.REAUTHENTICATION_FAILED)
    count = failed_attempts.count()
    field(dialog, "Reason").fill("Record the periodic review of this version.")
    dialog.get_by_role("button", name="Sign review").click()
    expect(dialog.get_by_text(services.SHOWN_CHANGED, exact=True).first).to_be_visible()
    expect(who).to_contain_text(signer.get_full_name())
    expect(answer).to_be_checked()
    expect(field(dialog, "Note")).to_have_value(note)
    expect(field(dialog, "Your password")).to_have_value("")
    assert failed_attempts.count() == count
    assert not Review.objects.filter(version=version).exists()

    fill_signature(dialog, signer.username, demo.password)
    field(dialog, "Reason").fill("Record the periodic review of this version.")
    dialog.get_by_role("button", name="Sign review").click()
    expect(dialog).to_be_hidden()
    row = panel.get_by_role("table", name="Reviews").locator("tbody tr").filter(has_text=note)
    expect(row).to_contain_text(signer.get_full_name())
    assert Review.objects.get(version=version).sign_off.signer_name == signer.get_full_name()
    assert not page.console_errors


def test_leap_month_preview_and_signed_due_date_follow_the_signature_clock(page, demo, monkeypatch):
    document = Document.objects.get(number="FRM-SR-004")
    version = document.versions.get(label="1")
    supervisor = User.objects.get(username="demo_supervisor")
    services.set_review_period(
        actor=supervisor,
        document=document,
        review_months=1,
        reason="Synthetic monthly review interval.",
        expected_revision=document.revision,
    )

    # The seeded version is already effective on both laboratory days.
    first_year = services.laboratory_today().year + 1
    year = next(candidate for candidate in range(first_year, first_year + 9) if isleap(candidate))
    zone = timezone.get_default_timezone()
    now = datetime(year, 1, 31, 23, 59, 59, tzinfo=zone)
    assert version.effective_from < now.date()
    monkeypatch.setattr(timezone, "now", lambda: now)
    sign_in(page, "demo_technical", demo.password)
    page.goto(reverse("documents:detail", args=[document.pk]))
    panel = page.get_by_role("region", name="Periodic review")
    panel.get_by_role("link", name="Review version 1").click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog.get_by_role("group", name="Your review")).to_contain_text(
        f"on {year}-02-29 if you sign today"
    )
    dialog.get_by_label("No change needed", exact=True).check()
    fill_signature(dialog, "demo_technical", demo.password)

    now += timedelta(seconds=2)
    field(dialog, "Reason").fill("Record the periodic review of this version.")
    dialog.get_by_role("button", name="Sign review").click()
    expect(dialog).to_be_hidden()
    due = panel.get_by_text("Next review", exact=True).locator("xpath=following-sibling::dd")
    expect(due).to_contain_text(f"{year}-03-01")
    record = Review.objects.get(version=version)
    assert record.reviewed_on == record.sign_off.signed_at.astimezone(zone).date() == now.date()
    assert not page.console_errors
