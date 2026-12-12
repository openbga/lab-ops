"""The operator's character limit includes the multi-line text accepted by the browser."""

import re

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from signing_helpers import fill_signature

from documents.models import Document, Review

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("scripts", [True, False], ids=["scripted", "native"])
@pytest.mark.parametrize("operation", ["review", "period"])
def test_two_thousand_characters_with_a_line_break_can_be_saved(
    new_context, demo, operation, scripts
):
    page = new_context(java_script_enabled=scripts).new_page()
    document = Document.objects.get(number="FRM-SR-004")
    version = document.versions.get(label="1")
    detail = reverse("documents:detail", args=[document.pk])
    if operation == "review":
        sign_in(page, "demo_technical", demo.password)
        page.goto(reverse("documents:version-review", args=[document.pk, version.pk]))
        page.get_by_label("Revision needed", exact=True).check()
        textarea = field(page, "Note")
        field(page, "Reason").fill("Record the periodic review.")
        fill_signature(page, "demo_technical", demo.password)
        button_name = "Sign review"
    else:
        sign_in(page, "demo_supervisor", demo.password)
        page.goto(reverse("documents:review-period", args=[document.pk]))
        field(page, "Review period, in months").fill("12")
        textarea = field(page, "Reason")
        button_name = "Save review period"

    content = "a" * 999 + "\n" + "b" * 1000
    textarea.fill(content)
    assert textarea.evaluate("el => el.textLength === 2000 && el.validity.valid")
    form_url = page.url
    with page.expect_response(lambda r: r.request.method == "POST" and r.url == form_url) as sent:
        page.get_by_role("button", name=button_name, exact=True).click()
    if sent.value.status == 200:
        error = page.get_by_text(re.compile(r"^Ensure this value has at most")).first
        pytest.fail(f"Browser counted 2000 characters. Server validation: {error.inner_text()}")
    expect(page).to_have_url(re.compile(re.escape(detail) + "$"))
    if operation == "review":
        note = Review.objects.get(version=version).note
        assert note.splitlines() == content.splitlines()
    else:
        document.refresh_from_db()
        assert document.review_months == 12
