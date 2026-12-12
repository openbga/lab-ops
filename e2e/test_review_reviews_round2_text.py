"""Review text through the real document forms and their stored history."""

import json
import re

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from signing_helpers import fill_signature

from core.models import AuditEvent
from documents.forms import ReviewForm
from documents.models import Document, Review
from documents.sample import text_pdf

pytestmark = pytest.mark.django_db(transaction=True)


def fill_to_limit(page, label, first_line):
    """An exact 2,000-character note with consecutive and separated newlines."""
    start = first_line + "\n\néchantillon\n"
    text = start + "m" * (1999 - len(start)) + "."
    control = field(page, label)
    control.fill(text)
    assert control.input_value() == text
    assert len(text) == 2000
    return text


def save(page, label, document):
    page.get_by_role("button", name=label, exact=True).click()
    detail = reverse("documents:detail", args=[document.pk])
    expect(page).to_have_url(re.compile(re.escape(detail) + "$"))


@pytest.mark.parametrize("scripts", [True, False], ids=["scripted", "native"])
def test_upload_withdraw_and_retire_keep_every_line_at_the_limit(new_context, demo, scripts):
    document = Document.objects.get(number="FRM-SR-004")
    events = AuditEvent.objects.filter(object_type="documents.document", object_id=str(document.pk))
    page = new_context(java_script_enabled=scripts).new_page()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("documents:version-add", args=[document.pk]))
    page.locator("input[type=file]").set_input_files(
        {"name": "synthetic.pdf", "mimeType": "application/pdf", "buffer": text_pdf(["Round two"])}
    )
    field(page, "Version").fill("round-2")
    summary = fill_to_limit(page, "Change summary", "Synthetic change summary.")
    save(page, "Upload version", document)
    draft = document.versions.get(label="round-2")
    assert draft.change_summary == summary

    page.goto(reverse("documents:version-withdraw", args=[document.pk, draft.pk]))
    withdrawal = fill_to_limit(page, "Reason", "Synthetic withdrawal reason.")
    save(page, "Withdraw version", document)
    draft.refresh_from_db()
    assert draft.withdrawal_reason == withdrawal
    assert events.get(action="document.version_withdrawn").reason == withdrawal

    page.goto(reverse("documents:retire", args=[document.pk]))
    retirement = fill_to_limit(page, "Reason", "Synthetic retirement reason.")
    save(page, "Retire document", document)
    document.refresh_from_db()
    assert document.retirement_reason == retirement
    assert events.get(action="document.retired").reason == retirement


@pytest.mark.parametrize("scripts", [True, False], ids=["scripted", "native"])
def test_full_length_note_and_period_reason_match_signature_and_audit(new_context, demo, scripts):
    document = Document.objects.get(number="FRM-SR-004")
    current = document.versions.get(label="1")
    page = new_context(java_script_enabled=scripts).new_page()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("documents:review-period", args=[document.pk]))
    field(page, "Review period, in months").fill("12")
    reason = fill_to_limit(page, "Reason", "Synthetic period reason.")
    save(page, "Save review period", document)
    event = AuditEvent.objects.get(
        object_type="documents.document",
        object_id=str(document.pk),
        action="document.review_period_set",
        after={"review_months": 12},
    )
    assert event.reason == reason
    page.context.clear_cookies()
    sign_in(page, "demo_technical", demo.password)
    page.goto(reverse("documents:version-review", args=[document.pk, current.pk]))
    page.get_by_label("Revision needed", exact=True).check()
    note = fill_to_limit(page, "Note", "Synthetic review note.")
    field(page, "Reason").fill("Record the periodic review.")
    fill_signature(page, "demo_technical", demo.password)
    save(page, "Sign review", document)
    row = Review.objects.get(version=current)
    assert row.note == note
    assert json.loads(row.sign_off.content)["record"]["review"]["note"] == note


@pytest.mark.xfail(
    strict=True,
    reason="Documented boundary (round 2, finding 10): a browser counts a text field's limit "
    "in UTF-16 units, so a character outside the Basic Multilingual Plane counts twice there; "
    "the server counts characters. Every text field of the application has this maxlength.",
)
def test_valid_unicode_note_keeps_its_last_character_when_signed(page, demo):
    document = Document.objects.get(number="FRM-SR-004")
    current = document.versions.get(label="1")
    sign_in(page, "demo_technical", demo.password)
    page.goto(reverse("documents:version-review", args=[document.pk, current.pk]))
    page.get_by_label("Revision needed", exact=True).check()
    # A surname containing a supplementary-plane character, then a final marked word.
    prefix = "Reviewer 𠮷川\n"
    note = prefix + "a" * (2000 - len(prefix) - len(" END.")) + " END."
    assert ReviewForm.base_fields["note"].clean(note) == note
    textarea = field(page, "Note")
    textarea.click()
    page.keyboard.insert_text(note)
    field(page, "Reason").fill("Record the periodic review.")
    fill_signature(page, "demo_technical", demo.password)
    save(page, "Sign review", document)
    row = Review.objects.get(version=current)
    assert json.loads(row.sign_off.content)["record"]["review"]["note"] == row.note
    assert row.note == note, (
        f"Entered {len(note)} characters ending ' END.', "
        f"signed {len(row.note)} ending {row.note[-5:]!r}"
    )
