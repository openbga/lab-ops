"""Create and work a recurring checklist from the browser with synthetic desk tasks.

Pass --screenshots-dir .local/checklist-shots to include all six viewport and theme combinations
and save the new surfaces.
"""

import re
import secrets
from datetime import timedelta
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import contrast_failures, field, make_user, pick, sign_in, theme_samples
from playwright.sync_api import expect
from signing_helpers import fill_signature
from test_documentation import help_article, open_help

from accounts.models import User
from checklists.models import ChecklistTemplate, FollowUp
from core.lookups import staff_label
from core.models import Lab
from core.modules import set_enabled
from desk.models import Channel
from jobs import runner
from jobs.models import JobOutcome
from locations.models import INITIAL_LABORATORY_ID, STARTER, PerformingLaboratory
from taxonomy.models import RequestCategory
from taxonomy.services import create_category
from teams.services import add_member, create_team

pytestmark = pytest.mark.django_db(transaction=True)

MANAGER = "demo_admin"
ASSIGNEE = "demo_technical"
SUPERVISOR = "demo_supervisor"
TEMPLATE_TITLE = "Dispatch desk opening and cover"
COVER = "Confirm cover for the desk"
CALLBACKS = "Check the callback queue"
CATEGORY = "Dispatch desk follow-up"
TICKET_SUBJECT = "Arrange cover for the dispatch desk"
NONCONFORMANCE_TITLE = "Dispatch callback queue was unavailable"
CORRECTION_COMMENT = "The queue did not load when I checked again."
CORRECTION_REASON = "I marked the result for the wrong queue."
RETIREMENT_REASON = "The dispatch desk changed its opening schedule."

SCREENSHOT_VIEWS = [(width, theme) for width in (1280, 360, 430) for theme in ("light", "dark")]


@pytest.fixture
def checklist_password(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    password = secrets.token_urlsafe(20)
    manager = make_user(MANAGER, password, "admin")
    assignee = make_user(ASSIGNEE, password, "technical")
    make_user(SUPERVISOR, password, "supervisor")
    make_user("demo_client_services", password, "client_services")
    Lab.objects.create(name="Example Dispatch Laboratory")
    PerformingLaboratory.objects.get_or_create(pk=INITIAL_LABORATORY_ID, defaults=STARTER)
    for key in ("checklists", "nonconformance", "documents"):
        set_enabled(
            actor=manager,
            key=key,
            enabled=True,
            expected_revision=0,
            reason="Set up the synthetic dispatch desk.",
        )
    team = create_team(actor=manager, name="Dispatch", is_default=True)
    add_member(actor=manager, team=team, user=assignee)
    group = create_category(actor=manager, key="dispatch-desk", name="Dispatch desk")
    create_category(
        actor=manager,
        key="dispatch-desk-follow-up",
        name=CATEGORY,
        parent=group,
        default_team=team,
        client_may_raise=False,
    )
    return password


def open_dialog(page, opener, submit_label):
    opener.press("Enter")
    dialog = page.get_by_role("dialog").and_(page.locator("#vr-form-dialog"))
    expect(dialog.get_by_role("button", name=submit_label, exact=True)).to_be_visible()
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    return dialog


def submit(dialog, label):
    dialog.get_by_role("button", name=label, exact=True).press("Enter")


def action(page, label):
    return page.get_by_role("main").get_by_role("link", name=label, exact=True)


def item(page, label):
    return page.get_by_role("row").filter(has_text=label)


def item_action(row, label):
    # A failed item can have several actions, grouped in a shared action menu.
    if row.get_by_role("button", name=re.compile(r"^Actions\b")).count():
        row.get_by_role("button", name=re.compile(r"^Actions\b")).press("Enter")
    return row.get_by_role("link", name=re.compile(rf"^{label}\b"))


def run_scheduler(now):
    [result] = runner.run(only=["generate_checklists"], now=now)
    assert result.outcome == JobOutcome.SUCCEEDED, result


def switch_account(page, username, password):
    page.context.clear_cookies()
    sign_in(page, username, password)
    expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()


def create_schedule(page, day, capture):
    page.goto(reverse("checklists:list"))
    expect(page.get_by_role("heading", level=1, name="Checklists")).to_be_visible()
    capture("checklists")
    open_help(page)
    expect(help_article(page)).to_have_attribute("data-vr-documentation-id", "checklists-list")
    page.get_by_role("button", name="Close documentation").press("Enter")
    action(page, "Checklist templates").press("Enter")
    expect(page.get_by_role("heading", level=1, name="Checklist templates")).to_be_visible()
    capture("templates")
    opener = action(page, "New template").first
    dialog = open_dialog(page, opener, "Create template")
    expect(field(dialog, "Title")).to_be_focused()
    page.keyboard.press("Escape")
    expect(opener).to_be_focused()

    dialog = open_dialog(page, opener, "Create template")
    expect(field(dialog, "Title")).to_be_focused()
    capture("create-template", dialog)
    field(dialog, "Title").fill(TEMPLATE_TITLE)
    field(dialog, "Items").fill(f"{COVER}\n{CALLBACKS}")
    pick(field(dialog, "Frequency"), label="Daily")
    field(dialog, "First due date").fill(day.isoformat())
    pick(field(dialog, "Staff member"), label=staff_label(User.objects.get(username=ASSIGNEE)))
    capture("create-template-assignment", dialog, reveal=field(dialog, "Performing laboratory"))
    submit(dialog, "Create template")
    expect(dialog).to_be_hidden()
    template = ChecklistTemplate.objects.get(title=TEMPLATE_TITLE)
    expect(page).to_have_url(re.compile(reverse("checklists:template", args=[template.pk]) + r"$"))
    capture("template")
    return template


def record_and_correct(page, capture):
    first = item(page, COVER)
    second = item(page, CALLBACKS)
    expect(action(page, "Sign run")).to_have_count(0)
    dialog = open_dialog(page, item_action(first, "Record result"), "Save result")
    capture("record-result", dialog)
    dialog.get_by_role("button", name="Help", exact=True).press("Enter")
    expect(help_article(page)).to_have_attribute("data-vr-documentation-id", "checklists-result")
    page.get_by_role("button", name="Close documentation").press("Enter")
    dialog.get_by_role("radio", name="Failed", exact=True).check()
    submit(dialog, "Save result")
    comment = field(dialog, "Comment")
    expect(comment).to_have_attribute("aria-invalid", "true")
    expect(comment).to_be_focused()
    expect(dialog.get_by_role("radio", name="Failed", exact=True)).to_be_checked()
    capture("result-validation", dialog)
    comment.fill("The opening shift had no cover.")
    submit(dialog, "Save result")
    expect(first).to_contain_text("The opening shift had no cover.")

    dialog = open_dialog(page, item_action(second, "Record result"), "Save result")
    dialog.get_by_role("radio", name="Done", exact=True).check()
    field(dialog, "Comment").fill("The queue looked ready when I opened it.")
    submit(dialog, "Save result")
    expect(second).to_contain_text("Done")

    dialog = open_dialog(page, item_action(second, "Correct result"), "Save correction")
    dialog.get_by_role("radio", name="Failed", exact=True).check()
    field(dialog, "Comment").fill(CORRECTION_COMMENT)
    submit(dialog, "Save correction")
    reason = field(dialog, "Reason for correction")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    expect(field(dialog, "Comment")).to_have_value(CORRECTION_COMMENT)
    expect(dialog.get_by_role("radio", name="Failed", exact=True)).to_be_checked()
    capture("correct-result", dialog)
    reason.fill(CORRECTION_REASON)
    submit(dialog, "Save correction")
    expect(second).to_contain_text(CORRECTION_COMMENT)
    expect(second).to_contain_text("Failed")


def open_ticket(page, run, capture):
    row = item(page, COVER)
    dialog = open_dialog(page, item_action(row, "Open ticket"), "Open ticket")
    category = RequestCategory.objects.get(key="dispatch-desk-follow-up")
    pick(field(dialog, "Category"), value=str(category.pk))
    field(dialog, "Subject").fill(TICKET_SUBJECT)
    field(dialog, "Internal note").fill("Confirm which desk can cover the opening shift.")
    capture("open-ticket", dialog)
    submit(dialog, "Open ticket")
    expect(dialog).to_be_hidden()
    ticket = FollowUp.objects.get(result__run=run, result__position=1).ticket
    assert ticket.channel == Channel.INTERNAL
    expect(
        row.locator(f'a[href="{reverse("desk:request-detail", args=[ticket.pk])}"]')
    ).to_be_visible()


def raise_nonconformance(page, run, capture):
    row = item(page, CALLBACKS)
    dialog = open_dialog(page, item_action(row, "Raise nonconformance"), "Raise nonconformance")
    field(dialog, "Title").fill(NONCONFORMANCE_TITLE)
    what_happened = field(dialog, "What happened")
    expect(what_happened).not_to_have_value(CORRECTION_COMMENT)
    what_happened.fill("The opening shift could not access the callback queue.")
    pick(field(dialog, "Severity"), label="Minor")
    capture("raise-nonconformance", dialog)
    submit(dialog, "Raise nonconformance")
    expect(dialog).to_be_hidden()
    record = FollowUp.objects.get(result__run=run, result__position=2).nonconformance
    expect(
        row.locator(f'a[href="{reverse("nonconformance:detail", args=[record.pk])}"]')
    ).to_be_visible()


def close_schedule(page, template, cancelled_run, capture):
    page.goto(reverse("checklists:templates"))
    expect(action(page, template.number)).to_be_visible()
    capture("templates-populated")
    action(page, template.number).press("Enter")
    dialog = open_dialog(page, action(page, "Retire template"), "Retire template")
    capture("retire-template", dialog)
    field(dialog, "Reason for retiring").fill(RETIREMENT_REASON)
    submit(dialog, "Retire template")
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("main")).to_contain_text("Retired")
    capture("retired-template")
    action(page, "Record history").press("Enter")
    expect(page.get_by_role("heading", level=1, name="Record history")).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text(RETIREMENT_REASON)
    capture("template-history")

    page.goto(reverse("checklists:detail", args=[cancelled_run.pk]))
    dialog = open_dialog(page, action(page, "Cancel run"), "Cancel run")
    capture("cancel-run", dialog)
    field(dialog, "Reason for cancelling").fill("Another desk covered the opening shift.")
    submit(dialog, "Cancel run")
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("main")).to_contain_text("Cancelled")
    expect(
        page.get_by_role("main").get_by_role("link", name=re.compile("^Record result"))
    ).to_have_count(0)
    capture("cancelled-run")


@pytest.mark.parametrize(("width", "theme"), [(1280, "light"), (360, "dark")])
def test_schedule_results_sign_follow_up_and_retire(
    page, checklist_password, width, theme, request
):
    page.set_viewport_size({"width": width, "height": 900})
    page.emulate_media(color_scheme=theme)
    screenshot_dir = request.config.getoption("--screenshots-dir") if width == 1280 else None
    layout_issues = []

    def capture(surface, dialog=None, *, reveal=None):
        views = SCREENSHOT_VIEWS if screenshot_dir else [(width, theme)]
        for capture_width, capture_theme in views:
            if screenshot_dir:
                page.set_viewport_size({"width": capture_width, "height": 900})
                page.emulate_media(color_scheme=capture_theme)
            expect(page.locator("html")).to_have_attribute("data-bs-theme", capture_theme)
            case = f"{surface}-{capture_width}-{capture_theme}"
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), case
            if dialog is not None:
                assert dialog.locator(".modal-body").evaluate(
                    "el => el.scrollWidth <= el.clientWidth + 1"
                ), case
            layout_issues.extend(
                f"{case}: {issue}" for issue in contrast_failures(theme_samples(page))
            )
            if screenshot_dir:
                path = Path(screenshot_dir) / f"{case}.png"
                if reveal is not None:
                    reveal.scroll_into_view_if_needed()
                page.screenshot(path=path)
        if screenshot_dir:
            page.set_viewport_size({"width": width, "height": 900})
            page.emulate_media(color_scheme=theme)

    switch_account(page, MANAGER, checklist_password)
    now = timezone.now()
    today = timezone.localdate(now)
    first_due = today - timedelta(days=1)
    template = create_schedule(page, first_due, capture)
    assert not template.runs.exists()
    run_scheduler(now)
    run_scheduler(now)
    signed_run, cancelled_run = template.runs.order_by("due_on")
    assert (signed_run.due_on, cancelled_run.due_on) == (first_due, today)

    switch_account(page, "demo_client_services", checklist_password)
    page.goto(reverse("checklists:list"))
    expect(action(page, signed_run.number)).to_have_count(0)
    assert page.request.get(reverse("checklists:detail", args=[signed_run.pk])).status == 404

    switch_account(page, ASSIGNEE, checklist_password)
    page.goto(reverse("checklists:list"))
    expect(action(page, "Checklist templates")).to_have_count(0)
    expect(action(page, signed_run.number)).to_be_visible()
    capture("assigned-checklists")
    due_url = f"{reverse('due:work')}?kind=checklist-run"
    page.goto(due_url)
    due_row = page.get_by_role("row").filter(
        has=page.get_by_role("link", name=signed_run.number, exact=True)
    )
    expect(due_row).to_contain_text("Overdue")
    capture("due")
    action(page, signed_run.number).press("Enter")
    expect(item(page, CALLBACKS)).to_be_visible()
    capture("open-run")
    record_and_correct(page, capture)
    open_ticket(page, signed_run, capture)

    dialog = open_dialog(page, action(page, "Sign run"), "Sign run")
    expect(dialog).to_contain_text(CORRECTION_COMMENT)
    capture("sign-run", dialog)
    if screenshot_dir:
        capture("sign-run-credentials", dialog, reveal=field(dialog, "Your password"))
    fill_signature(dialog, ASSIGNEE, checklist_password)
    submit(dialog, "Sign run")
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("main")).to_contain_text("Signed")
    correction_url = reverse("checklists:result", args=[signed_run.pk, 2])
    expect(item(page, CALLBACKS).locator(f'a[href="{correction_url}"]')).to_have_count(0)
    capture("signed-run")
    if screenshot_dir:
        capture("signed-run-verification", reveal=page.get_by_text("Matches what was signed"))
    raise_nonconformance(page, signed_run, capture)
    action(page, "Record history").press("Enter")
    expect(page.get_by_role("heading", level=1, name="Record history")).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text(CORRECTION_REASON)
    expect(page.get_by_role("main")).to_contain_text("Verified")
    capture("run-history")

    page.goto(due_url)
    expect(action(page, signed_run.number)).to_have_count(0)
    expect(action(page, cancelled_run.number)).to_be_visible()

    switch_account(page, SUPERVISOR, checklist_password)
    close_schedule(page, template, cancelled_run, capture)
    run_scheduler(now + timedelta(days=1))
    assert template.runs.count() == 2
    assert not layout_issues, "\n".join(layout_issues)
    assert not page.console_errors
