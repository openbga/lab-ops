"""Recurrence pages, signed closing and scheduled-job row on desktop and phone layouts."""

import re
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from helpers import field, sign_in
from playwright.sync_api import expect
from test_documentation import help_article
from test_workflow_watch_for_recurrence import form_of, sideways, the_mark

from accounts.models import User
from jobs.models import Notice, NoticeStatus
from nonconformance import capa_services, capa_views, recurrence
from nonconformance.capa_forms import SettingsForm
from nonconformance.tests.test_capa_services import check, reopen, status
from nonconformance.tests.test_recurrence import correct
from nonconformance.tests.test_recurrence import reopen as reopen_watched
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls

pytestmark = pytest.mark.django_db(transaction=True)


def read_help(page, surface, document):
    surface.locator("[data-vr-documentation-toggle]:visible").first.click()
    guide = help_article(page)
    expect(guide).to_have_attribute("data-vr-documentation-id", document)
    expect(guide.get_by_role("heading", name="Common tasks").first).to_be_visible()
    page.get_by_role("button", name="Close documentation", exact=True).click()


def test_find_mark_read_its_help_and_cancel_back_to_the_record(page, demo, view):
    mark = the_mark()
    capa = mark.watch.capa
    nc = mark.nonconformance
    sign_in(page, "demo_technical", demo.password)
    problems = []
    page.goto(reverse("nonconformance:recurrence-list"), wait_until="domcontentloaded")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    read_help(page, page, "nonconformance-recurrence-list")
    if view.phone:
        page.get_by_role("button", name=re.compile("^Filter and sort")).click()
    search = page.get_by_role("searchbox", name="Search", exact=True)
    search.fill(nc.number.lower())
    page.get_by_role("button", name="Apply", exact=True).click()
    row = page.locator("table tbody tr").filter(has_text=nc.number)
    expect(row).to_contain_text(mark.area)
    expect(row).to_contain_text("Waiting for a decision")
    sideways(page, "filtered recurrence list", problems)
    row.get_by_role("link", name=capa.number, exact=True).click()
    expect(page).to_have_url(re.compile("#recurrence-heading$"))
    panel = page.locator("section[aria-labelledby=recurrence-heading]")
    expect(panel).to_contain_text("Watching")
    expect(panel).to_contain_text(nc.number)
    closing = page.locator("section[aria-labelledby=closing-heading] details").first
    closing.locator("summary").click()
    expect(closing.get_by_role("heading", name="Recurrence watch")).to_be_visible()
    expect(closing).to_contain_text(f"For {mark.watch.period_days} days")
    sideways(page, "signed closing", problems)
    opener = panel.get_by_role("link", name=re.compile("Record decision"))
    opener.click()
    form = form_of(page, "Record decision")
    expect(form).to_contain_text(nc.number)
    expect(form).to_contain_text(mark.area)
    read_help(page, form, "nonconformance-recurrence-decision")
    sideways(page, "recurrence decision", problems)
    form.get_by_role("link", name="Cancel", exact=True).click()
    expect(form).to_be_hidden()
    expect(opener).to_be_focused()
    mark.refresh_from_db()
    assert mark.is_waiting
    panel.get_by_role("link", name=nc.number, exact=True).click()
    panel = page.locator("section[aria-labelledby=recurrence-heading]")
    expect(panel.get_by_role("link", name=capa.number, exact=True)).to_be_visible()
    sideways(page, "nonconformance recurrence panel", problems)
    assert not problems, problems
    assert not page.console_errors


def test_close_again_and_review_the_failed_notice_on_both_layouts(page, demo, view):
    mark = the_mark()
    capa = mark.watch.capa
    admin = User.objects.get(username="demo_admin")
    world = SimpleNamespace(capa=capa, lead=admin, agent=capa.owner)
    reopen(world)
    status(world, "effectiveness_check")
    check(world)
    # Use a synthetic failed notice without contacting a mail service.
    Notice.objects.update_or_create(
        recipient=capa.owner,
        topic=recurrence.TOPIC,
        object_id=mark.pk,
        defaults={
            "reference": capa.number,
            "events": [recurrence.EVENT],
            "next_attempt_at": timezone.now(),
            "status": NoticeStatus.FAILED,
            "sent_at": None,
            "not_sent_reason": "",
            "attempts": 4,
            "last_error": "OSError",
        },
    )
    sign_in(page, "demo_admin", demo.password)
    problems = []
    page.goto(reverse("nonconformance:capa-settings"))
    expect(field(page, "Recurrence watch (days)")).to_have_value("180")
    read_help(page, page, "nonconformance-capa-settings")
    sideways(page, "CAPA lists", problems)
    page.goto(reverse("nonconformance:capa-close", args=[capa.pk]))
    form = form_of(page, "Sign and close")
    expect(form).to_contain_text("For 180 days")
    expect(form).to_contain_text(mark.area)
    read_help(page, form, "nonconformance-capa-close")
    sideways(page, "close CAPA", problems)
    page.goto(reverse("jobs:overview"))
    row = page.locator("tbody tr").filter(has_text="Possible recurrence of a closed CAPA")
    expect(row).to_contain_text("Failed")
    expect(row).to_contain_text(capa.owner.get_full_name())
    link = row.get_by_role("link", name=capa.number, exact=True)
    expect(link).to_have_attribute("href", reverse("nonconformance:capa-detail", args=[capa.pk]))
    read_help(page, page, "jobs-overview")
    sideways(page, "scheduled jobs with recurrence notice", problems)
    assert not problems, problems
    assert not page.console_errors


# Adopted in round 2 (the reviewer's e2e/test_review_recurrence_round2.py, appended here so the
# file keeps its place in the sorted list CI splits by): a corrected record's original mark after
# its CAPA has reopened.
def test_decider_sees_original_classification_and_current_capa_status(page, demo, view):
    mark = the_mark()
    world = SimpleNamespace(capa=mark.watch.capa, lead=User.objects.get(username="demo_admin"))
    new_area = "Synthetic corrected shipping area"
    correct(world, mark.nonconformance, area=new_area)
    reopen_watched(world)
    sign_in(page, "demo_admin", demo.password)
    page.goto(reverse("nonconformance:recurrence-decision", args=[mark.pk]))
    form = form_of(page, "Record decision")
    expect(form).to_contain_text("when its area was")
    expect(form).to_contain_text(mark.area)
    expect(form).to_contain_text(mark.get_source_display())
    expect(form).not_to_contain_text(new_area)
    expect(form).to_contain_text(f"{world.capa.number} is open again")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    problems = []
    sideways(page, "decision after correction and reopening", problems)
    assert not problems and not page.console_errors


# Adopted in round 3 (the reviewer's e2e/test_review_recurrence_round3.py, appended here so the
# file keeps its place in the sorted list CI splits by): retry a form drawn by the release before.
class PreviousSettingsForm(SettingsForm):
    recurrence_watch_days = None


def test_supervisor_can_retry_an_older_form_without_losing_the_period(page, demo, view):
    sign_in(page, "demo_supervisor", demo.password)
    original = capa_services.current_settings()
    assert original.recurrence_watch_days == 180
    with patch.object(capa_views, "SettingsForm", PreviousSettingsForm):
        page.goto(reverse("nonconformance:capa-settings"))
        expect(page.locator('[name="recurrence_watch_days"]')).to_have_count(0)
    risk = field(page, "Risk levels")
    risk.fill("High\nHIGH")
    page.locator("[name=reason]").fill("Apply the revised procedure.")
    page.get_by_role("button", name="Save lists", exact=True).first.click()
    expect(
        page.get_by_text("Each risk level is listed once: HIGH.", exact=False).first
    ).to_be_visible()
    expect(field(page, "Recurrence watch (days)")).to_have_value("180")
    expect(risk).to_have_value("High\nHIGH")
    problems = []
    sideways(page, "refused older CAPA settings form", problems)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    risk.fill("Routine\nHigh")
    page.locator("[name=reason]").fill("Apply the revised procedure.")
    page.get_by_role("button", name="Save lists", exact=True).first.click()
    expect(page.get_by_text("CAPA lists saved.", exact=True).first).to_be_visible()
    saved = capa_services.current_settings()
    assert saved.recurrence_watch_days == 180 and saved.risk_levels == ["Routine", "High"]
    assert not problems and not page.console_errors


# Adopted in round 4 (the reviewer's e2e/test_review_recurrence_round4.py, appended here so the
# file keeps its place in the sorted list CI splits by).
def test_invalid_settings_keep_the_typing_and_show_the_other_save(page, demo, view):
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("nonconformance:capa-settings"))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    current = capa_services.current_settings()
    capa_services.save_settings(
        reason="Align the lists with the revised procedure.",
        actor=User.objects.get(username="demo_admin"),
        expected_revision=current.revision,
        risk_levels="\n".join(current.risk_levels),
        root_cause_methods="\n".join(current.root_cause_methods),
        recurrence_watch_days=40,
    )
    field(page, "Risk levels").fill("Synthetic level")
    field(page, "Recurrence watch (days)").fill("731")
    page.locator("[name=reason]").fill("Apply the revised procedure.")
    page.get_by_role("button", name="Save lists", exact=True).first.click()
    expect(page.get_by_text(capa_services.SETTINGS_STALE, exact=True).first).to_be_visible()
    expect(
        page.get_by_text("Enter 1 to 730 days, or leave it empty.", exact=True).first
    ).to_be_visible()
    expect(field(page, "Recurrence watch (days)")).to_have_value("731")
    expect(field(page, "Risk levels")).to_have_value("Synthetic level")
    assert capa_services.current_settings().recurrence_watch_days == 40
    problems = []
    sideways(page, "stale CAPA lists with a field error", problems)
    assert not problems and not page.console_errors


# Adopted in round 5 (the reviewer's e2e/test_review_recurrence_round5.py, appended here so the
# file keeps its place in the sorted list CI splits by).
def test_mark_dates_and_decision_help_survive_a_change_of_laboratory_zone(page, demo, view):
    mark = the_mark()
    nc, watch = mark.nonconformance, mark.watch
    shown = mark.marked_at.astimezone(watch.laboratory_zone).date()
    alternate = next(
        key
        for key in ("Pacific/Kiritimati", "Pacific/Pago_Pago")
        if mark.marked_at.astimezone(ZoneInfo(key)).date() != shown
    )
    sign_in(page, "demo_technical", demo.password)
    problems = []
    with override_settings(TIME_ZONE=alternate):
        page.goto(reverse("nonconformance:recurrence-list"))
        expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
        grid = page.locator('table[data-vr-grid="nonconformance.recurrences"]')
        if page.viewport_size["width"] < 576:
            page.get_by_role("button", name="Filter and sort").click()
            sheet = page.get_by_role("dialog", name="Filter and sort")
            sheet.get_by_role("button", name="Columns").click()
            columns = page.get_by_role("dialog", name="Columns", exact=True)
            columns.get_by_role("checkbox", name="Marked", exact=True).check()
            page.keyboard.press("Escape")
            expect(columns).to_be_hidden()
            if sheet.is_visible():
                page.keyboard.press("Escape")
                expect(sheet).to_be_hidden()
        row = grid.get_by_role("row").filter(has_text=nc.number)
        expect(row.locator("time")).to_have_text(shown.isoformat())
        row.get_by_role("link", name=nc.number, exact=True).click()
        panel = page.locator('section[aria-labelledby="recurrence-heading"]')
        expect(panel).to_contain_text(f"Marked {shown.isoformat()}")
        panel.get_by_role("link", name="Record decision", exact=False).click()
        form = form_of(page, "Record decision")
        raised = nc.raised_at.astimezone(watch.laboratory_zone).date()
        expect(form).to_contain_text(f"raised {raised.isoformat()}, marked {shown.isoformat()}")
        form.locator("[data-vr-documentation-toggle]:visible").first.click()
        guide = help_article(page)
        expect(guide).to_contain_text("Investigating if its plan was never approved")
        expect(guide).to_contain_text("otherwise Implementing")
        page.get_by_role("button", name="Close documentation", exact=True).click()
        sideways(page, "decision after a zone change", problems)
        form.get_by_role("link", name="Cancel", exact=True).click()
        expect(form).to_be_hidden()
    mark.refresh_from_db()
    assert mark.is_waiting and not problems and not page.console_errors


# Adopted in round 6 (the reviewer's e2e/test_review_recurrence_round6.py, appended here so the
# file keeps its place in the sorted list CI splits by).
def test_staff_can_find_the_marked_dates_calendar_on_each_page(page, demo, view):
    mark = the_mark()
    sign_in(page, "demo_technical", demo.password)
    page.goto(reverse("nonconformance:recurrence-list"))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    zone = re.compile(r"time zone as it was when that row's CAPA closed")
    for section in ("Columns", "Possible recurrence"):
        if section == "Possible recurrence":
            grid = page.locator('table[data-vr-grid="nonconformance.recurrences"]')
            grid.get_by_role("link", name=mark.nonconformance.number, exact=True).click()
            panel = page.locator('section[aria-labelledby="recurrence-heading"]')
            expect(panel.get_by_text(zone)).to_be_visible()
        page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
        guide = help_article(page)
        guide.get_by_role("searchbox", name="Find a field or action").fill("time zone")
        reference = guide.locator("details").filter(
            has=page.locator("summary").filter(has_text=section)
        )
        expect(reference.get_by_text(zone)).to_be_visible()
        page.get_by_role("button", name="Close documentation", exact=True).click()
    assert not page.console_errors


# Review round 7: an incomplete decision after a colleague decided keeps the note.
def test_incomplete_dialog_shows_the_other_reviewers_decision_and_keeps_the_note(page, demo, view):
    mark = the_mark()
    sign_in(page, "demo_technical", demo.password)
    page.goto(reverse("nonconformance:capa-detail", args=[mark.watch.capa_id]))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    panel = page.locator('section[aria-labelledby="recurrence-heading"]')
    panel.get_by_role("link", name="Record decision", exact=False).click()
    form = form_of(page, "Record decision")
    draft = "The owner was comparing the two collection sheets."
    field(form, "Note").fill(draft)

    colleague = Client(enforce_csrf_checks=True)
    colleague.force_login(User.objects.get(username="demo_supervisor"))
    url = reverse("nonconformance:recurrence-decision", args=[mark.pk])
    fields = PostedControls(colleague.get(url)).values
    saved_note = "Both records describe the same collection step."
    assert (
        colleague.post(url, {**fields, "decision": "recurrence", "note": saved_note}).status_code
        == 302
    )

    form.get_by_role("button", name="Record decision", exact=True).click()
    notice = form.get_by_role("alert").get_by_text(recurrence.DECIDED, exact=True)
    expect(notice).to_be_visible()
    expect(field(form, "Note")).to_have_value(draft)
    problems = []
    sideways(page, "decision completed by a second reviewer", problems)
    form.get_by_role("link", name="Cancel", exact=True).click()
    discard = page.get_by_role("dialog", name="Discard unsaved changes?")
    discard.get_by_role("button", name="Discard changes", exact=True).click()
    expect(form).to_be_hidden()
    page.reload()
    expect(panel).to_contain_text(saved_note)
    expect(panel.get_by_role("link", name="Record decision", exact=False)).to_have_count(0)
    mark.refresh_from_db()
    assert mark.decision_note == saved_note
    assert not problems and not page.console_errors
