"""The planned effectiveness check of a CAPA, in the browser on the demonstration laboratory (on a
phone and a desktop, in both themes): the owner plans the check in the form dialog and a field error
keeps the typing; a change to an approved plan asks for a reason; the supervisor reads the check on
the Approve plan page and finds it in the Approved revisions panel; before its day the check cannot
be recorded; a check that finds the plan not effective returns the CAPA to Implementing and the next
check needs a later day; the Plan check form is completed with the keyboard; and a long unbroken
word in what will be checked does not make the page or its panel scroll sideways."""

# Named to sort late: CI splits the files into jobs by their
# position in name order, and a name placed among the others moves every later file to another job
# (shard 3 then ran past its 60-minute limit).

import re
from datetime import date, timedelta

import pytest
from conftest import DESKTOP, NARROW, Lab
from django.utils import timezone
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from signing_helpers import fill_signature
from test_capa import dialog_of
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

SIZES = [pytest.param(DESKTOP, id="desktop"), pytest.param(NARROW, id="phone")]
TITLE = "Synthetic: planned check journey CAPA"
ACTION = "Synthetic: log every label printer change."
WHAT = "Synthetic: read the printer change log for a month; no change goes unlogged."
LONG_WORD = "Synthetic-" + "unbroken-check-word-" * 9 + "end"


def today():
    return timezone.localdate()


def later(days):
    return (today() + timedelta(days=days)).isoformat()


def fresh(capa):
    return type(capa).objects.get(pk=capa.pk)


def user(name):
    from accounts.models import User

    return User.objects.get(username=f"demo_{name}")


def change(operation, capa, role="admin", **values):
    capa = fresh(capa)
    return operation(actor=user(role), capa=capa, expected_revision=capa.revision, **values)


@pytest.fixture
def capa(demo: Lab):
    """A CAPA owned by client services, investigating, with one action for the technical staff
    member and no check planned."""
    from nonconformance import capa_services as service

    capa = service.raise_capa(
        actor=user("admin"),
        title=TITLE,
        problem="Synthetic problem.",
        origin="trend",
        owner=user("client_services"),
    )
    capa = change(
        service.record_investigation,
        capa,
        reason="Record the findings of the review.",
        extent="",
        risk_level="",
        risk_reasoning="",
        root_cause="Synthetic cause.",
        root_cause_method="",
    )
    change(
        service.add_action,
        capa,
        reason="Address the cause found in the review.",
        kind="corrective",
        description=ACTION,
        owner=user("technical"),
        due_on=today() + timedelta(days=7),
        done_when="Synthetic evidence.",
    )
    return fresh(capa)


def plan(capa, what=WHAT, day=None, reason="Check that the revised process works."):
    from nonconformance import capa_services as service

    return change(
        service.plan_check,
        capa,
        check_plan=what,
        check_from=date.fromisoformat(day) if day else today(),
        reason=reason,
    )


def approve(capa):
    from nonconformance import capa_services as service

    change(service.submit_plan, capa, note="The proposed plan is ready for review.")
    return change(
        service.approve_plan,
        capa,
        reason="The proposed actions address the cause.",
        role="supervisor",
    )


def reach_check(capa, day=None):
    """Plan the check (from `day`, today by default), approve the plan, do and verify the action
    and move the CAPA to Effectiveness check."""
    from nonconformance import capa_services as service
    from nonconformance.models import CapaAction

    plan(capa, day=day)
    approve(capa)
    action = CapaAction.objects.get(capa=capa, description=ACTION)
    change(service.finish_action, capa, role="technical", action=action, note="Synthetic: done.")
    change(
        service.verify_action,
        capa,
        note="The evidence confirms completion.",
        action=CapaAction.objects.get(pk=action.pk),
        result="verified",
    )
    change(
        service.change_status,
        capa,
        reason="Move to the next stage of the investigation.",
        status="effectiveness_check",
    )
    return fresh(capa)


def open_capa(page: Page, capa):
    page.goto(f"/quality/capas/{capa.pk}/")
    expect(page.get_by_role("heading", level=1)).to_contain_text(TITLE)


def panel_of(page: Page):
    return page.locator("section[aria-labelledby=effectiveness-heading]")


def ready(dialog):
    """Visible is not ready: the dialog's form is inert until it has loaded."""
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    return dialog


def no_overflow(page: Page, where: str, problems: list):
    if page.viewport_size["width"] < 576:  # the phone checks also cover the 44px touch targets
        check(page, where, problems)
    elif page.evaluate("document.documentElement.scrollWidth > window.innerWidth"):
        problems.append(f"{where}: the page scrolls sideways")
    sideways = panel_of(page).evaluate("el => el.scrollWidth - el.clientWidth")
    if sideways > 0:
        problems.append(f"{where}: the Effectiveness check panel scrolls sideways by {sideways}px")


def test_the_owner_plans_the_check_and_a_field_error_keeps_the_typing(page: Page, demo, capa, view):
    from nonconformance.models import Capa

    problems = []
    sign_in(page, "demo_client_services", demo.password)
    open_capa(page, capa)
    panel = panel_of(page)
    expect(panel).to_contain_text("Not planned yet")
    panel.get_by_role("link", name="Plan check", exact=True).click()
    dialog = ready(dialog_of(page))
    submit = dialog.get_by_role("button", name="Save planned check", exact=True)
    if view.phone:
        check(page, "Plan check dialog", problems)

    # A blank "what" is refused and the day typed stays.
    field(dialog, "Can be done from").fill(later(10))
    submit.click()
    expect(dialog).to_contain_text("required")
    assert dialog.locator("input[name=check_from]").input_value() == later(10)
    assert Capa.objects.get(pk=capa.pk).check_plan == ""

    # A past day is refused and the words typed stay.
    dialog.locator("[name=reason]").fill("Confirm the change works.")
    field(dialog, "What will be checked").fill(WHAT)
    field(dialog, "Can be done from").fill(later(-3))
    submit.click()
    expect(dialog).to_contain_text("Choose today or a later day.")
    expect(field(dialog, "What will be checked")).to_have_value(WHAT)
    assert Capa.objects.get(pk=capa.pk).check_plan == ""

    field(dialog, "Can be done from").fill(later(10))
    submit.click()
    expect(page.get_by_text("Effectiveness check planned.")).to_be_visible()
    panel = panel_of(page)
    expect(panel).to_contain_text("What will be checked")
    expect(panel).to_contain_text(WHAT)
    expect(panel).to_contain_text("Can be done from")
    expect(panel).to_contain_text(later(10))
    expect(panel.get_by_role("link", name="Change planned check", exact=True)).to_be_visible()
    saved = Capa.objects.get(pk=capa.pk)
    assert (saved.check_plan, saved.check_from.isoformat()) == (WHAT, later(10))
    no_overflow(page, f"CAPA page with a planned check ({view.theme})", problems)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
    assert not problems, "\n".join(problems)


def test_a_change_to_the_check_of_an_approved_plan_asks_for_a_reason(page: Page, demo, capa):
    from nonconformance.models import Capa

    page.set_viewport_size(NARROW)
    plan(capa)
    approved = approve(capa)
    sign_in(page, "demo_client_services", demo.password)
    open_capa(page, approved)
    panel_of(page).get_by_role("link", name="Change planned check", exact=True).click()
    dialog = ready(dialog_of(page))
    field(dialog, "What will be checked").fill(WHAT + " Also read the weekly review.")
    field(dialog, "Can be done from").fill(later(12))
    submit = dialog.get_by_role("button", name="Save planned check", exact=True)
    submit.click()
    expect(dialog).to_contain_text("required")
    assert Capa.objects.get(pk=capa.pk).check_from.isoformat() == today().isoformat()
    field(dialog, "Reason").fill("Synthetic: the label printers need longer to show a trend.")
    submit.click()
    expect(page.get_by_text("Effectiveness check planned.")).to_be_visible()
    expect(page.get_by_text("Plan changed", exact=True)).to_be_visible()
    expect(panel_of(page)).to_contain_text(later(12))
    expect(panel_of(page)).to_contain_text("Also read the weekly review.")
    assert Capa.objects.get(pk=capa.pk).plan_changed
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


@pytest.mark.parametrize("size", SIZES)
def test_the_supervisor_signs_the_check_and_finds_it_in_the_approved_revisions(
    page: Page, demo, capa, size
):
    from nonconformance import capa_services as service
    from nonconformance.models import Capa

    page.set_viewport_size(size)
    plan(capa, day=later(14))
    change(service.submit_plan, capa, note="The proposed plan is ready for review.")
    sign_in(page, "demo_supervisor", demo.password)
    open_capa(page, capa)
    page.get_by_role("link", name="Approve plan", exact=True).click()
    dialog = ready(dialog_of(page))
    expect(dialog).to_contain_text("Effectiveness check")
    expect(dialog).to_contain_text(WHAT)
    expect(dialog).to_contain_text(later(14))
    fill_signature(dialog, "demo_supervisor", demo.password)
    dialog.locator("[name=reason]").fill("The proposal addresses the recorded cause.")
    dialog.get_by_role("button", name="Sign approval", exact=True).click()
    expect(dialog).to_be_hidden()
    approvals = page.locator("section[aria-labelledby=approvals-heading]")
    expect(approvals.get_by_role("heading", name="Revision 1")).to_be_visible()
    expect(approvals).to_contain_text("Effectiveness check: what will be checked")
    expect(approvals).to_contain_text(WHAT)
    expect(approvals).to_contain_text(later(14))
    assert Capa.objects.get(pk=capa.pk).approved_revision == 1
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_before_its_day_the_check_cannot_be_recorded(page: Page, demo, capa):
    reach_check(capa, day=later(5))
    page.set_viewport_size(NARROW)
    sign_in(page, "demo_client_services", demo.password)
    open_capa(page, capa)
    panel = panel_of(page)
    record = panel.get_by_role("button", name="Record effectiveness", exact=True)
    expect(record).to_be_disabled()
    expect(panel).to_contain_text(f"The check can be done from {later(5)}.")
    expect(panel).to_contain_text("(not yet)")
    expect(panel.get_by_role("link", name="Record effectiveness", exact=True)).to_have_count(0)
    expect(panel.get_by_role("link", name=re.compile("check$"))).to_have_count(0)


@pytest.mark.parametrize("size", SIZES)
def test_not_effective_returns_the_capa_to_implementing_and_the_next_check_needs_a_later_day(
    page: Page, demo, capa, size
):
    from nonconformance.models import Capa, CapaCheck

    page.set_viewport_size(size)
    reach_check(capa)  # the check can be done today
    sign_in(page, "demo_client_services", demo.password)
    open_capa(page, capa)
    panel_of(page).get_by_role("link", name="Record effectiveness", exact=True).click()
    dialog = ready(dialog_of(page))
    expect(dialog).to_contain_text(WHAT)
    dialog.get_by_label("Not effective", exact=True).check()
    field(dialog, "What was checked").fill("Synthetic: two printer changes went unlogged.")
    dialog.get_by_role("button", name="Record effectiveness", exact=True).click()
    expect(page.get_by_text("Effectiveness check recorded.")).to_be_visible()
    assert Capa.objects.get(pk=capa.pk).status == "implementing"
    assert CapaCheck.objects.get(capa=capa).result == "not_effective"
    expect(page.get_by_text("Not effective", exact=True).first).to_be_visible()
    expect(page.get_by_text("found revision 1 of the plan not effective").first).to_be_visible()
    panel = panel_of(page)
    expect(panel.get_by_role("heading", name="Check 1: not effective")).to_be_visible()

    # The next check needs a day after the one that failed.
    panel.get_by_role("link", name=re.compile("^(Plan check|Change planned check)$")).click()
    dialog = ready(dialog_of(page))
    submit = dialog.get_by_role("button", name="Save planned check", exact=True)
    field(dialog, "What will be checked").fill("Synthetic: read the log for another month.")
    field(dialog, "Reason").fill("Synthetic: the first check found the plan not effective.")
    field(dialog, "Can be done from").fill(later(0))
    submit.click()
    expect(dialog).to_contain_text(f"Choose a day after {later(0)}")
    assert Capa.objects.get(pk=capa.pk).check_plan == WHAT
    expect(field(dialog, "Reason")).to_have_value(
        "Synthetic: the first check found the plan not effective."
    )
    field(dialog, "Can be done from").fill(later(30))
    submit.click()
    expect(page.get_by_text("Effectiveness check planned.")).to_be_visible()
    expect(panel_of(page)).to_contain_text(later(30))
    assert Capa.objects.get(pk=capa.pk).check_from.isoformat() == later(30)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_the_plan_check_form_is_completed_and_saved_with_the_keyboard(page: Page, demo, capa):
    from nonconformance.models import Capa

    page.emulate_media(color_scheme="dark")
    sign_in(page, "demo_client_services", demo.password)
    open_capa(page, capa)
    link = panel_of(page).get_by_role("link", name="Plan check", exact=True)
    link.focus()
    # Escape closes the form and gives the focus back to the control that opened it.
    page.keyboard.press("Enter")
    dialog = ready(dialog_of(page))
    expect(dialog.locator(":focus")).to_have_count(1)  # the focus moved into the form
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(link).to_be_focused()

    page.keyboard.press("Enter")
    dialog = ready(dialog_of(page))
    field(dialog, "Reason").focus()
    page.keyboard.type("Check that the revised procedure works.")
    field(dialog, "What will be checked").focus()
    page.keyboard.type(WHAT)
    page.keyboard.press("Tab")
    expect(field(dialog, "Can be done from")).to_be_focused()
    page.keyboard.type(later(9))
    page.keyboard.press("Enter")
    expect(page.get_by_text("Effectiveness check planned.")).to_be_visible()
    saved = Capa.objects.get(pk=capa.pk)
    assert (saved.check_plan, saved.check_from.isoformat()) == (WHAT, later(9))
    expect(panel_of(page)).to_contain_text(WHAT)
    # The focus is on the page again, not lost with the closed dialog.
    expect(page.locator("#vr-form-dialog")).to_be_hidden()
    assert page.evaluate(
        "!document.getElementById('vr-form-dialog').contains(document.activeElement)"
    )
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_a_long_unbroken_word_does_not_make_the_page_or_the_panel_scroll_sideways(
    page: Page, demo, capa, view
):
    problems = []
    plan(capa, what=LONG_WORD, day=later(6))
    sign_in(page, "demo_client_services", demo.password)
    open_capa(page, capa)
    expect(panel_of(page)).to_contain_text(LONG_WORD)
    no_overflow(page, f"CAPA page with a long word ({view.theme})", problems)
    panel_of(page).get_by_role("link", name="Change planned check", exact=True).click()
    dialog = ready(dialog_of(page))
    expect(field(dialog, "What will be checked")).to_have_value(LONG_WORD)
    no_overflow(page, f"Plan check dialog with a long word ({view.theme})", problems)
    assert not problems, "\n".join(problems)
