"""Register, sign and evaluate a synthetic proficiency event through the staff workspace."""

import re
import secrets
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import DESKTOP
from django.urls import reverse
from django.utils import timezone
from helpers import field, make_user, pick, sign_in, sign_out
from playwright.sync_api import Locator, Page, expect
from signing_helpers import fill_signature

from core.lookups import staff_label
from core.models import Lab, LabModule
from nonconformance.models import Nonconformance, ProficiencyEvent, Severity, Source

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.confirmation]

PHONE_SMALL = {"width": 360, "height": 780}
PHONE_LARGE = {"width": 430, "height": 900}
PROGRAM = "Example program review"
REFERENCE = "SPR-01"
CORRECTED_REFERENCE = "SPR-01A"
REFERENCE_REASON = "Use the reference on the revised program notice."
SCORE = "070.00 points"
EVALUATION = "Recorded the outcome from the first program notice."
CORRECTED_SCORE = "085.00 points"
CORRECTED_EVALUATION = "Recorded the outcome from the amended program notice."
EVALUATION_REASON = "The program issued an amended notice."


def _open_form(trigger: Locator, title: str) -> Locator:
    trigger.press("Enter")
    dialog = trigger.page.get_by_role("dialog", name=title, exact=True)
    expect(dialog).to_be_visible()
    return dialog


def _submit(dialog: Locator, label: str) -> None:
    dialog.get_by_role("button", name=label, exact=True).press("Enter")
    expect(dialog).to_be_hidden()


def _review_layout(surface: Locator, theme: str, name: str, screenshots: str | None) -> None:
    page = surface.page
    original = page.viewport_size
    try:
        for size in (PHONE_SMALL, PHONE_LARGE, DESKTOP):
            page.set_viewport_size(size)
            expect(surface).to_be_visible()
            expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
            width = size["width"]
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
                f"{name} overflows at {width}px in {theme} theme"
            )
            assert page.locator("#vr-form-dialog.show .modal-body").evaluate_all(
                "bodies => bodies.every(el => el.scrollWidth <= el.clientWidth)"
            ), f"{name} dialog overflows at {width}px in {theme} theme"
            if screenshots:
                filename = f"proficiency-{name}-{width}-{theme}.png"
                page.screenshot(path=Path(screenshots) / filename, animations="disabled")
    finally:
        page.set_viewport_size(original)


def _open_register(page: Page, *, mobile: bool) -> None:
    if mobile:
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu", exact=True
        ).press("Enter")
        expect(page.get_by_role("dialog", name="Primary")).to_be_focused()
    quality = page.get_by_role("list", name="Quality", exact=True)
    register = quality.get_by_role("link", name="Proficiency testing", exact=True)
    expect(register).to_be_visible()
    register.press("Enter")
    expect(page).to_have_url(reverse("nonconformance:proficiency-list"))


@pytest.mark.parametrize(
    ("theme", "journey_size"),
    [
        pytest.param("light", DESKTOP, id="desktop-light"),
        pytest.param("dark", PHONE_SMALL, id="phone-dark"),
    ],
)
def test_record_proficiency_event_and_correct_evaluation(page: Page, request, theme, journey_size):
    page.set_viewport_size(journey_size)
    page.emulate_media(color_scheme=theme)
    mobile = journey_size["width"] < 576
    screenshots = request.config.getoption("--screenshots-dir")
    password = secrets.token_urlsafe(24)
    Lab.objects.create(name="Example Laboratory")
    LabModule.objects.create(key="nonconformance", is_enabled=True)
    coordinator = make_user("pt_coordinator", password, "admin")
    analyst = make_user("pt_analyst", password, "technical")
    director = make_user("pt_director", password, "supervisor")
    due_on = timezone.localdate() + timedelta(days=14)

    sign_in(page, coordinator.username, password)
    _open_register(page, mobile=mobile)
    main = page.get_by_role("main")
    expect(main.get_by_role("heading", level=1)).to_have_text("Proficiency testing")
    new = main.get_by_role("link", name="New proficiency event", exact=True).first
    dialog = _open_form(new, "New proficiency event")
    expect(field(dialog, "Program")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(new).to_be_focused()

    dialog = _open_form(new, "New proficiency event")
    field(dialog, "Program").fill(PROGRAM)
    field(dialog, "External reference").fill(REFERENCE)
    field(dialog, "Due date").fill(due_on.isoformat())
    pick(field(dialog, "Analyst"), label=staff_label(analyst))
    pick(field(dialog, "Director"), label=staff_label(director))
    _review_layout(dialog, theme, "create", screenshots)
    _submit(dialog, "Create proficiency event")
    expect(page.get_by_text("Proficiency event created.", exact=True)).to_be_visible()
    event = ProficiencyEvent.objects.get(reference=REFERENCE)
    detail_url = reverse("nonconformance:proficiency-detail", args=[event.pk])
    expect(page).to_have_url(detail_url)
    expect(main.get_by_text("Awaiting analyst", exact=True)).to_be_visible()

    dialog = _open_form(main.get_by_role("link", name="Correct event", exact=True), "Correct event")
    field(dialog, "External reference").fill(CORRECTED_REFERENCE)
    field(dialog, "Reason").fill(REFERENCE_REASON)
    _submit(dialog, "Correct event")
    expect(page.get_by_text("Event corrected.", exact=True)).to_be_visible()
    expect(main.get_by_role("region", name="History")).to_contain_text(REFERENCE_REASON)

    sign_out(page, who=r"^(E2E |Account)")
    sign_in(page, analyst.username, password)
    _open_register(page, mobile=mobile)
    if mobile:
        filters = main.get_by_role("button", name=re.compile(r"^Filter and sort"))
        filters.press("Enter")
        sheet = page.get_by_role("dialog", name="Filter and sort")
        expect(sheet).to_be_focused()
        page.keyboard.press("Escape")
        expect(sheet).to_be_hidden()
        expect(filters).to_be_focused()
        filters.press("Enter")
        expect(sheet).to_be_focused()
    search = page.get_by_role("search", name="Filter proficiency events", exact=True)
    search.get_by_role("searchbox").fill(CORRECTED_REFERENCE)
    pick(field(search, "Status"), label="Awaiting analyst")
    pick(field(search, "Assignment"), label="Assigned to me")
    search.get_by_role("button", name="Apply", exact=True).press("Enter")
    expect(page).to_have_url(re.compile(rf"[?&]q={CORRECTED_REFERENCE}(?:&|$)"))
    row = main.get_by_role("row").filter(has_text=CORRECTED_REFERENCE)
    expect(row).to_contain_text(PROGRAM)
    expect(row).to_contain_text("Awaiting analyst")
    _review_layout(row, theme, "register", screenshots)
    row.get_by_role("link", name=event.number, exact=True).press("Enter")
    expect(page).to_have_url(detail_url)

    for signer, role, next_stage in (
        (analyst, "analyst", "Awaiting director"),
        (director, "director", "Awaiting evaluation"),
    ):
        if role == "director":
            sign_out(page, who=r"^(E2E |Account)")
            sign_in(page, director.username, password)
            page.goto(detail_url)
        label = f"Sign as {role}"
        dialog = _open_form(main.get_by_role("link", name=label, exact=True), label)
        expect(dialog.get_by_role("heading", name=label, exact=True)).to_be_focused()
        facts = dialog.get_by_role("group", name="What you sign", exact=True)
        expect(facts.get_by_text(CORRECTED_REFERENCE, exact=True)).to_be_in_viewport()
        for fact in (
            event.number,
            PROGRAM,
            due_on.isoformat(),
            "Whole organization",
            analyst.get_full_name(),
            director.get_full_name(),
        ):
            expect(facts).to_contain_text(fact)
        _review_layout(dialog, theme, f"{role}-signature", screenshots)
        fill_signature(page, signer.username, password)
        _submit(dialog, label)
        expect(main.get_by_text(next_stage, exact=True)).to_be_visible()

    sign_out(page, who=r"^(E2E |Account)")
    sign_in(page, coordinator.username, password)
    page.goto(detail_url)
    record = "Record evaluation"
    dialog = _open_form(main.get_by_role("link", name=record, exact=True), record)
    field(dialog, "Score").fill(SCORE)
    dialog.get_by_role("radio", name="Unacceptable", exact=True).check()
    field(dialog, "Evaluation").fill(EVALUATION)
    dialog.get_by_role("button", name=record, exact=True).press("Enter")
    error = dialog.get_by_text("Choose a severity for the new nonconformance.", exact=True).last
    expect(error).to_be_in_viewport()
    assert error.evaluate(
        """el => {
            const box = el.getBoundingClientRect();
            const hit = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
            return el.contains(hit);
        }"""
    ), "The inline severity error is covered by the form actions"
    expect(field(dialog, "Severity")).to_be_focused()
    expect(field(dialog, "Score")).to_have_value(SCORE)
    expect(field(dialog, "Evaluation")).to_have_value(EVALUATION)
    expect(dialog.get_by_role("radio", name="Unacceptable", exact=True)).to_be_checked()
    _review_layout(dialog, theme, "evaluation-error", screenshots)
    pick(field(dialog, "Severity"), label="Minor")
    _submit(dialog, record)
    expect(page.get_by_text("Evaluation recorded.", exact=True)).to_be_visible()
    expect(main.get_by_text(SCORE, exact=True)).to_be_visible()
    event.refresh_from_db()
    nc = event.nonconformance
    assert nc.source == Source.PROFICIENCY
    assert nc.severity == Severity.MINOR
    nc_url = reverse("nonconformance:detail", args=[nc.pk])
    main.get_by_role("link", name=nc.number, exact=True).press("Enter")
    expect(page).to_have_url(nc_url)
    backlink = main.get_by_role("link", name=event.number, exact=True)
    backlink.scroll_into_view_if_needed()
    _review_layout(backlink, theme, "nonconformance-link", screenshots)
    backlink.press("Enter")
    expect(page).to_have_url(detail_url)

    correct = "Correct evaluation"
    dialog = _open_form(main.get_by_role("link", name=correct, exact=True), correct)
    expect(field(dialog, "Score")).to_have_value(SCORE)
    field(dialog, "Score").fill(CORRECTED_SCORE)
    dialog.get_by_role("radio", name="Acceptable", exact=True).check()
    field(dialog, "Evaluation").fill(CORRECTED_EVALUATION)
    field(dialog, "Reason").fill(EVALUATION_REASON)
    _submit(dialog, correct)
    expect(page.get_by_text("Evaluation corrected.", exact=True)).to_be_visible()
    evaluation = main.get_by_role("region", name="Evaluation", exact=True)
    expect(evaluation.get_by_text("Acceptable", exact=True)).to_be_visible()
    expect(evaluation.get_by_text(CORRECTED_SCORE, exact=True)).to_be_visible()
    expect(main.get_by_role("region", name="History")).to_contain_text(EVALUATION_REASON)
    expect(evaluation.get_by_role("link", name=nc.number, exact=True)).to_have_attribute(
        "href", nc_url
    )
    assert Nonconformance.objects.filter(source=Source.PROFICIENCY).count() == 1
    _review_layout(main, theme, "corrected-event", screenshots)
    assert page.console_errors == []
