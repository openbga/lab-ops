"""Follow synthetic service disruptions and continuity exercises in Chromium.

Pass --screenshots-dir .local/continuity-shots to capture the surfaces at 360, 430
and 1280 pixels in both themes.
"""

import re
import secrets
from datetime import datetime, time, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import contrast_failures, field, make_user, native_select, theme_samples
from playwright.sync_api import expect
from test_checklists import open_dialog, submit, switch_account
from test_documentation import help_article

from client_notices.services import withdraw
from client_notices.tests.factories import post_notice
from clients.models import Client
from continuity.models import Disruption, Exercise, Kind
from continuity.services import create
from core.models import Lab
from core.modules import set_enabled
from locations.models import INITIAL_LABORATORY_ID, STARTER, PerformingLaboratory

pytestmark = pytest.mark.django_db(transaction=True)

OUTAGE = "Dispatch phone outage"
LIMITED = "Reduced service desk hours"
AFFECTED = "The example dispatch desk phone line was unavailable."
ACTIONS = "The dispatch desk recorded a change to its contact listing."
RESTORE_REASON = "The dispatch office supplied the end time."
SCENARIO = "Desk rota exercise"
LESSONS = "The example rota listed the same backup contact twice."
CORRECTED_LESSONS = "The example rota listed the morning backup contact twice."
EXERCISE_REASON = "The exercise notes identify the duplicate as the morning contact."
SCREENSHOT_VIEWS = [(width, theme) for width in (360, 430, 1280) for theme in ("light", "dark")]


@pytest.fixture
def continuity_workspace(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
    password = secrets.token_urlsafe(20)
    admin = make_user("continuity-setup", password, "admin")
    supervisor = make_user("continuity-supervisor", password, "supervisor")
    supervisor.first_name, supervisor.last_name = "Avery", "Morgan"
    supervisor.save(update_fields=["first_name", "last_name"])
    Lab.objects.create(name="Example Dispatch Laboratory")
    PerformingLaboratory.objects.get_or_create(pk=INITIAL_LABORATORY_ID, defaults=STARTER)
    set_enabled(
        actor=admin,
        key="continuity",
        enabled=True,
        expected_revision=0,
        reason="Set up the example continuity registers.",
    )
    client = Client.objects.create(name="Example Collection Office", account_number="EXCOLLECT")
    make_user("continuity-client", password, client=client)
    notice = post_notice(supervisor, client=client, title="Dispatch phone update")
    withdraw(supervisor, notice, reason="The dispatch contact listing was updated.")
    other_notice = post_notice(supervisor, client=client, title="Reception opening hours")
    return password, supervisor, notice, other_notice


@pytest.fixture
def capture(page, width, theme, pytestconfig):
    viewport = {"width": width, "height": 900}
    output = pytestconfig.getoption("--screenshots-dir") if width == 1280 else None
    issues = []
    page.set_viewport_size(viewport)
    page.emulate_media(color_scheme=theme)

    def take(surface, dialog=None, *, reveal=None):
        for shot_width, shot_theme in SCREENSHOT_VIEWS if output else [(width, theme)]:
            case = f"continuity-{surface}-{shot_width}-{shot_theme}"
            if output:
                page.set_viewport_size({"width": shot_width, "height": 900})
                page.emulate_media(color_scheme=shot_theme)
                # Let the responsive grids relayout before measuring overflow.
                page.evaluate(
                    "() => new Promise(done => requestAnimationFrame("
                    "() => requestAnimationFrame(done)))"
                )
            expect(page.locator("html")).to_have_attribute("data-bs-theme", shot_theme)
            if page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"):
                overflows = page.evaluate("""() => [...document.querySelectorAll("body *")]
                    .filter(el => el.getBoundingClientRect().right > innerWidth + 1)
                    .slice(0, 5).map(el => el.id || el.className || el.tagName)""")
                issues.append(f"{case} has horizontal page overflow: {overflows}")
            if dialog is not None and dialog.locator(".modal-body").evaluate(
                "el => el.scrollWidth > el.clientWidth + 1"
            ):
                issues.append(f"{case} has horizontal dialog overflow")
            issues.extend(f"{case} {issue}" for issue in contrast_failures(theme_samples(page)))
            if output:
                if reveal is not None:
                    reveal.scroll_into_view_if_needed()
                page.screenshot(path=Path(output) / f"{case}.png", animations="disabled")
        if output:
            page.set_viewport_size(viewport)
            page.emulate_media(color_scheme=theme)

    yield take
    assert not issues, "\n".join(issues)


def heading(page, name):
    return page.get_by_role("heading", name=name, level=1, exact=True)


def link(scope, name):
    return scope.get_by_role("link", name=name, exact=True)


def action(page, name):
    return link(page.locator(".vr-page-actions"), name)


def check_help(page, scope, article_id, *, screenshot=None):
    trigger = scope.get_by_role("button", name="Help", exact=True)
    trigger.press("Enter")
    article = help_article(page)
    expect(article).to_have_attribute("data-vr-documentation-id", article_id)
    expect(article.get_by_role("heading", level=2).first).to_be_focused()
    if screenshot is not None:
        screenshot()
    page.keyboard.press("Escape")
    expect(article).to_be_hidden()
    expect(trigger).to_be_focused()


def open_register(page, width):
    if width < 576:
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu", exact=True
        ).press("Enter")
        drawer = page.get_by_role("dialog", name="Primary")
        expect(drawer).to_be_focused()
    link(page.locator("#vr-nav"), "Service disruptions").press("Enter")
    expect(heading(page, "Service disruptions")).to_be_visible()


def notice_control(dialog):
    return dialog.get_by_role("combobox", name=re.compile(r"^Client notice\b"))


def keyboard_pick_notice(dialog, notice, query):
    control = notice_control(dialog)
    control.press("Backspace")
    expect(native_select(control)).to_have_value("")
    control.press("ArrowDown")
    search = dialog.get_by_role("textbox", name="Filter options", exact=True)
    expect(search).to_be_focused()
    lookup = reverse("lookup", args=["continuity-notices"])

    def matches(response):
        url = urlsplit(response.url)
        return url.path == lookup and parse_qs(url.query).get("q") == [query]

    with dialog.page.expect_response(matches) as response:
        search.fill(query)
    assert response.value.ok
    option = dialog.get_by_role("option", name=f"{notice.number} · {notice.title}", exact=True)
    expect(option).to_be_visible()
    # The empty option and the original form option may precede a result.
    for key in ("ArrowDown", "ArrowDown", "ArrowUp", "ArrowUp"):
        if option.get_attribute("aria-selected") == "true":
            break
        search.press(key)
    expect(option).to_have_attribute("aria-selected", "true")
    search.press("Enter")
    expect(native_select(control)).to_have_value(str(notice.pk))


def log_disruption(page, start, notice, other_notice, capture):
    page.goto(reverse("client_notices:detail", args=[notice.pk]))
    expect(heading(page, notice.number)).to_be_visible()
    opener = action(page, "Log disruption")
    dialog = open_dialog(page, opener, "Log disruption")
    expect(dialog).to_have_accessible_name("Log disruption")
    expect(field(dialog, "Title")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()

    dialog = open_dialog(page, opener, "Log disruption")
    expect(native_select(notice_control(dialog))).to_have_value(str(notice.pk))
    capture("log-disruption", dialog)
    check_help(
        page, dialog, "continuity-form", screenshot=lambda: capture("disruption-help", dialog)
    )
    field(dialog, "Title").fill(OUTAGE)
    page.keyboard.press("Tab")
    service = dialog.get_by_role("combobox", name=re.compile(r"^Service\b"))
    expect(service).to_be_focused()
    service.press("ArrowDown")
    option = dialog.get_by_role("option", name="Outage", exact=True)
    expect(option).to_be_visible()
    service.press("o")
    expect(option).to_have_attribute("aria-selected", "true")
    service.press("Enter")
    expect(native_select(service)).to_have_value("outage")
    field(dialog, "Started at").fill(start.isoformat(timespec="minutes"))
    end = field(dialog, "Ended at")
    end.fill((start - timedelta(hours=1)).isoformat(timespec="minutes"))
    field(dialog, "What was affected").fill(AFFECTED)
    field(dialog, "Actions taken").fill(ACTIONS)
    keyboard_pick_notice(dialog, other_notice, "Reception")
    keyboard_pick_notice(dialog, notice, notice.number)

    submit(dialog, "Log disruption")
    expect(end).to_have_attribute("aria-invalid", "true")
    expect(end).to_be_focused()
    expect(field(dialog, "Title")).to_have_value(OUTAGE)
    expect(native_select(notice_control(dialog))).to_have_value(str(notice.pk))
    capture("disruption-validation", dialog)
    end.fill("")
    submit(dialog, "Log disruption")
    expect(dialog).to_be_hidden()

    disruption = Disruption.objects.get(title=OUTAGE)
    assert disruption.notice_id == notice.pk
    assert disruption.started_at == timezone.make_aware(start)
    expect(heading(page, disruption.number)).to_be_visible()
    expect(page.get_by_role("main").get_by_text("Ongoing", exact=True)).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text("Withdrawn")
    capture("ongoing-disruption")
    check_help(page, page.locator(".vr-topbar"), "continuity-detail")
    return disruption


def restore_disruption(page, disruption, end, capture):
    dialog = open_dialog(page, action(page, "Edit disruption"), "Save changes")
    expect(dialog).to_have_accessible_name("Edit disruption")
    expect(field(dialog, "Title")).to_be_focused()
    expect(field(dialog, "Title")).to_have_value(OUTAGE)
    check_help(page, dialog, "continuity-form")
    field(dialog, "Ended at").fill(end.isoformat(timespec="minutes"))
    reason = field(dialog, "Reason for change")
    reason.fill(RESTORE_REASON)
    capture("edit-disruption", dialog, reveal=reason)
    submit(dialog, "Save changes")
    expect(dialog).to_be_hidden()
    expect(heading(page, disruption.number)).to_be_visible()
    expect(page.get_by_role("main").get_by_text("Restored", exact=True)).to_be_visible()
    disruption.refresh_from_db()
    assert disruption.ended_at == timezone.make_aware(end)
    capture("restored-disruption")


def check_history(page, reason, capture, surface):
    link(page.get_by_role("main"), "Record history").press("Enter")
    expect(heading(page, "Record history")).to_be_visible()
    timeline = page.get_by_role("region", name="History", exact=True)
    expect(timeline.get_by_text(re.compile(r"^Revision 1 ·"))).to_be_visible()
    change = timeline.get_by_text(reason, exact=True)
    expect(change).to_be_visible()
    capture(surface, reveal=change)
    return timeline


def check_notice_links(page, disruption, supervisor, notice, other_notice, capture):
    for index in range(1, 6):
        create(
            actor=supervisor,
            title=f"Dispatch desk record {index}",
            kind=Kind.LIMITED,
            started_at=disruption.started_at - timedelta(days=index),
            affected="Example dispatch desk opening hours.",
            actions="The desk recorded its revised listing.",
            notice=notice,
        )
    unrelated = create(
        actor=supervisor,
        title=LIMITED,
        kind=Kind.LIMITED,
        started_at=disruption.started_at,
        affected="Example reception desk opening hours.",
        actions="The reception desk recorded its revised listing.",
        notice=other_notice,
    )
    url = reverse("client_notices:detail", args=[notice.pk])
    page.get_by_role("main").locator(f'a[href="{url}"]').press("Enter")
    expect(heading(page, notice.number)).to_be_visible()
    related = page.get_by_role("region", name="Service disruptions", exact=True)
    expect(related.get_by_role("link", name=re.compile(r"^DIS-\d{6}$"))).to_have_count(5)
    expect(link(related, disruption.number)).to_be_visible()
    expect(link(related, unrelated.number)).to_have_count(0)
    capture("notice-disruptions", reveal=link(related, disruption.number))
    link(related, disruption.number).press("Enter")
    expect(heading(page, disruption.number)).to_be_visible()
    page.get_by_role("main").locator(f'a[href="{url}"]').press("Enter")
    link(related, "All disruptions").press("Enter")
    expect(heading(page, "Service disruptions")).to_be_visible()
    register = page.get_by_role("main")
    table = register.get_by_role("table", name="Service disruptions")
    expect(table.get_by_role("link", name=re.compile(r"^DIS-\d{6}"))).to_have_count(6)
    expect(table.get_by_role("link", name=re.compile(rf"^{unrelated.number}\b"))).to_have_count(0)
    capture("filtered-disruptions")


def register_tab(page, name):
    tabs = page.get_by_role("navigation", name="Service disruptions and exercises", exact=True)
    return link(tabs, name)


def record_and_correct_exercise(page, day, capture):
    register_tab(page, "Continuity exercises").press("Enter")
    expect(heading(page, "Continuity exercises")).to_be_visible()
    capture("exercises-empty")
    check_help(page, page.locator(".vr-topbar"), "continuity-exercises")
    dialog = open_dialog(page, action(page, "Record exercise"), "Record exercise")
    expect(dialog).to_have_accessible_name("Record exercise")
    expect(field(dialog, "Exercise date")).to_be_focused()
    check_help(page, dialog, "continuity-exercise-form")
    field(dialog, "Exercise date").fill(day.isoformat())
    field(dialog, "Scenario").fill(SCENARIO)
    field(dialog, "Lessons learned").fill(LESSONS)
    capture("record-exercise", dialog)
    submit(dialog, "Record exercise")
    expect(dialog).to_be_hidden()
    exercise = Exercise.objects.get(scenario=SCENARIO)
    expect(heading(page, exercise.number)).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text(LESSONS)
    check_help(page, page.locator(".vr-topbar"), "continuity-exercise")

    dialog = open_dialog(page, action(page, "Correct exercise"), "Save changes")
    expect(dialog).to_have_accessible_name("Correct exercise")
    expect(field(dialog, "Exercise date")).to_be_focused()
    check_help(page, dialog, "continuity-exercise-form")
    expect(field(dialog, "Lessons learned")).to_have_value(LESSONS)
    field(dialog, "Lessons learned").fill(CORRECTED_LESSONS)
    field(dialog, "Reason for change").fill(EXERCISE_REASON)
    capture("correct-exercise", dialog)
    submit(dialog, "Save changes")
    expect(dialog).to_be_hidden()
    expect(heading(page, exercise.number)).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text(CORRECTED_LESSONS)
    capture("corrected-exercise")
    history = check_history(page, EXERCISE_REASON, capture, "exercise-history")
    expect(history).to_contain_text(LESSONS)
    expect(history).to_contain_text(CORRECTED_LESSONS)

    page.goto(reverse("continuity:exercises"))
    expect(link(page.get_by_role("main"), exercise.number)).to_be_visible()
    capture("exercises")
    register_tab(page, "Service disruptions").press("Enter")
    expect(heading(page, "Service disruptions")).to_be_visible()


@pytest.mark.parametrize(("width", "theme"), [(1280, "light"), (360, "dark")])
def test_log_restore_and_link_a_disruption_and_correct_an_exercise(
    page, continuity_workspace, width, capture
):
    password, supervisor, notice, other_notice = continuity_workspace
    day = timezone.localdate() - timedelta(days=2)
    start = datetime.combine(day, time(hour=9))
    switch_account(page, supervisor.username, password)
    open_register(page, width)
    capture("disruptions-empty")
    check_help(page, page.locator(".vr-topbar"), "continuity-list")

    disruption = log_disruption(page, start, notice, other_notice, capture)
    restore_disruption(page, disruption, start + timedelta(hours=1), capture)
    check_history(page, RESTORE_REASON, capture, "disruption-history")
    page.goto(reverse("continuity:detail", args=[disruption.pk]))
    check_notice_links(page, disruption, supervisor, notice, other_notice, capture)
    record_and_correct_exercise(page, day, capture)
    assert not page.console_errors, "\n".join(page.console_errors)
