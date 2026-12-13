"""A fresh clinic can rate its third resolution, reopen it and skip the next invitation."""

import csv

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, sign_out
from playwright.sync_api import Page, expect
from test_portal_requests import staff_status

from desk.models import ServiceRequest, Status
from desk.rating_models import RatingSettings

pytestmark = pytest.mark.django_db(transaction=True)


def check_layout(page, view):
    for width in (360, 390, 430) if view.phone else (1280, 1366):
        page.set_viewport_size({"width": width, "height": view.viewport["height"]})
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        assert page.locator("html").get_attribute("data-bs-theme") == view.theme


def choose_with_draft(page, question, *, choice, result, draft, filename):
    reply = page.get_by_role("region", name="Reply", exact=True)
    field(reply, "Your reply").fill(draft)
    files = reply.locator("input[type=file]")
    files.set_input_files(
        {"name": filename, "mimeType": "text/plain", "buffer": b"Synthetic pickup note."}
    )
    url = page.url
    question.get_by_role("button", name=choice, exact=True).press("Enter")
    outcome = page.get_by_text(result, exact=True)
    expect(outcome).to_be_visible()
    expect(outcome).to_be_focused()
    expect(question).to_have_count(0)
    expect(page).to_have_url(url)
    expect(field(reply, "Your reply")).to_have_value(draft)
    assert files.evaluate("input => input.files[0].name") == filename
    expect(reply.locator(".vr-files-item")).to_contain_text(filename)


def send_draft(page, filename):
    page.get_by_role("button", name="Send reply").click()
    expect(page.get_by_text("Reply sent to the laboratory.")).to_be_visible()
    expect(page.get_by_role("link", name=filename)).to_be_visible()


def test_rate_service_and_check_monthly_counts(page: Page, view: View, sign_in_as):
    sign_in_as("admin")
    page.goto(reverse("desk:reports"))
    panel = page.get_by_role("region", name="Service ratings", exact=True)
    expect(panel.get_by_text("2 responses out of 3 eligible resolutions")).to_be_visible()
    check_layout(page, view)
    with page.expect_download() as download:
        panel.get_by_role("button", name="Download CSV").press("Enter")
    with download.value.path().open(encoding="utf-8-sig") as csv_file:
        assert list(csv.reader(csv_file))[1:] == [
            ["Eligible resolutions", "3"],
            ["Responses", "2"],
            ["Satisfied", "1"],
            ["Neutral", "1"],
            ["Dissatisfied", "0"],
        ]
    page.get_by_role("link", name="Service rating settings").press("Enter")
    dialog = page.get_by_role("dialog", name="Service rating settings")
    enabled = dialog.get_by_role("checkbox", name="Ask for service ratings")
    expect(enabled).to_be_checked()
    check_layout(page, view)
    enabled.press("Space")
    dialog.get_by_role("button", name="Save settings").press("Enter")
    reason = field(dialog, "Reason")
    expect(reason).to_be_focused()
    expect(enabled).not_to_be_checked()
    reason.fill("Pause while reviewing this month.")
    dialog.get_by_role("button", name="Save settings").press("Enter")
    expect(page.get_by_text("Service rating settings saved.")).to_be_visible()
    expect(panel.get_by_text("2 responses out of 3 eligible resolutions")).to_be_visible()
    assert not RatingSettings.objects.get().enabled
    page.get_by_role("link", name="Service rating settings").press("Enter")
    expect(enabled).not_to_be_checked()
    enabled.check()
    expect(enabled).to_be_checked()
    field(dialog, "Reason").fill("Resume after the review.")
    dialog.get_by_role("button", name="Save settings").press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Service rating settings saved.")).to_be_visible()
    assert RatingSettings.objects.get().enabled
    sign_out(page, who=r"^(Demo |Account$)")

    sign_in_as("client")
    ticket = ServiceRequest.objects.get(subject="Pickup at the courier desk")
    url = reverse("portal:request-detail", args=[ticket.number])
    page.goto(url)
    question = page.get_by_role(
        "region", name="How satisfied were you with the service on this request?"
    )
    expect(question).to_be_visible()
    check_layout(page, view)
    for label in ("Satisfied", "Neutral", "Dissatisfied", "Skip"):
        choice = question.get_by_role("button", name=label, exact=True)
        expect(choice).to_be_visible()
        if view.phone:
            assert choice.bounding_box()["height"] >= 44
    choose_with_draft(
        page,
        question,
        choice="Dissatisfied",
        result="Service rating saved.",
        draft="Could you also confirm the collection time?",
        filename="pickup.txt",
    )
    ticket.refresh_from_db()
    assert ticket.status == Status.RESOLVED and not ticket.is_complaint

    send_draft(page, "pickup.txt")
    expect(question).to_have_count(0)
    staff_status(ticket.number, "resolved", summary="Collection time confirmed.")
    page.goto(url)
    choose_with_draft(
        page,
        question,
        choice="Skip",
        result="Question skipped.",
        draft="Can you confirm tomorrow's pickup as well?",
        filename="schedule.txt",
    )
    send_draft(page, "schedule.txt")
    sign_out(page, who=r"^(Demo |Account$)")

    sign_in_as("supervisor")
    page.goto(reverse("desk:reports"))
    expect(page.get_by_role("link", name="Service rating settings")).to_have_count(0)
    expect(panel.get_by_text("3 responses out of 4 eligible resolutions")).to_be_visible()
    expect(
        panel.get_by_role("row").filter(has_text="Dissatisfied").get_by_role("cell")
    ).to_have_text("1")
    assert page.console_errors == []
