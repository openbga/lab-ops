"""Verifying CAPA actions and giving them more time, in the browser on the demonstration
laboratory (on a phone and a desktop): the person marks an action done, the CAPA's owner does not
verify it and a supervisor does; the person asks for more time, a supervisor grants one request
and refuses the next; and a refused save keeps what was typed. Every form opens in the shared form
dialog."""

import re
from datetime import timedelta

import pytest
from conftest import DESKTOP, NARROW, Lab
from django.utils import timezone
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from signing_helpers import fill_signature
from test_capa import dialog_of, plan_row, sign_in_fresh
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

SIZES = [pytest.param(DESKTOP, id="desktop"), pytest.param(NARROW, id="phone")]
TITLE = "Synthetic: verification journey CAPA"
FIRST = "Synthetic: log every label printer change."
SECOND = "Synthetic: review the label template each month."
NOT_VERIFIED = "Not verified: return it to its person"
VERIFIED = "Verified: it was done as planned"
GRANT = "Grant: move its due date to the date asked for"
REFUSE = "Refuse: keep its due date"


def iso(days):
    return (timezone.localdate() + timedelta(days=days)).isoformat()


@pytest.fixture
def plan(demo: Lab):
    """An approved plan of two actions for the technical staff member, owned by client services
    (a supervisor, the administrator, approves it through the service)."""
    from accounts.models import User
    from nonconformance import capa_services as service

    admin = User.objects.get(username="demo_admin")
    owner = User.objects.get(username="demo_client_services")
    person = User.objects.get(username="demo_technical")

    def fresh(capa):
        return type(capa).objects.get(pk=capa.pk)

    capa = service.raise_capa(
        actor=admin, title=TITLE, problem="Synthetic problem.", origin="trend", owner=owner
    )
    capa = service.record_investigation(
        reason="Record the findings of the review.",
        actor=admin,
        capa=capa,
        expected_revision=capa.revision,
        extent="",
        risk_level="",
        risk_reasoning="",
        root_cause="Synthetic cause.",
        root_cause_method="",
    )
    for days, text in ((7, FIRST), (20, SECOND)):
        service.add_action(
            reason="Address the cause found in the review.",
            actor=admin,
            capa=capa,
            expected_revision=fresh(capa).revision,
            kind="corrective",
            description=text,
            owner=person,
            due_on=timezone.localdate() + timedelta(days=days),
            done_when="Synthetic evidence.",
        )
    service.plan_check(
        reason="Confirm the planned actions will work.",
        actor=admin,
        capa=fresh(capa),
        expected_revision=fresh(capa).revision,
        check_plan="Synthetic: read the log for a month.",
        check_from=timezone.localdate(),
    )
    capa = service.submit_plan(
        note="The proposed plan is ready for review.",
        actor=admin,
        capa=fresh(capa),
        expected_revision=fresh(capa).revision,
    )
    service.approve_plan(
        reason="The proposed actions address the cause.",
        actor=User.objects.get(username="demo_supervisor"),
        capa=capa,
        expected_revision=fresh(capa).revision,
    )
    return fresh(capa)


def open_plan(page: Page, capa):
    page.goto(f"/quality/capas/{capa.pk}/")
    expect(page.get_by_role("heading", level=1)).to_contain_text(TITLE)


def use(row, name):
    """One control shows as a button of its own, several in the row's Actions menu."""
    menu = row.get_by_role("button", name=re.compile("^Actions"))
    if menu.count():
        menu.click()
    row.get_by_role("link", name=name, exact=True).click()


def controls(row):
    """The names of the controls the row offers."""
    menu = row.get_by_role("button", name=re.compile("^Actions"))
    if menu.count():
        menu.click()
        names = row.get_by_role("link").all_inner_texts()
        menu.click()
        return [name.strip() for name in names]
    return [name.strip() for name in row.get_by_role("link").all_inner_texts()]


def extension_row(page: Page, text):
    return page.locator("table[aria-labelledby=extensions-heading] tbody tr").filter(has_text=text)


def action_list_rows(page: Page, show):
    page.goto(f"/quality/capas/actions/?show={show}")
    return page.locator("table.vr-table tbody tr")


def mark_done(page: Page, row, text):
    use(row, "Mark done")
    dialog = dialog_of(page)
    field(dialog, "What was done").fill(text)
    dialog.get_by_role("button", name="Mark done", exact=True).click()
    expect(page.get_by_text("Action marked done.")).to_be_visible()


@pytest.mark.parametrize("size", SIZES)
def test_a_done_action_is_not_verified_then_done_again_then_verified(
    page: Page, demo: Lab, plan, size
):
    page.set_viewport_size(size)
    problems = []
    sign_in(page, "demo_technical", demo.password)
    open_plan(page, plan)
    row = plan_row(page, FIRST)
    assert controls(row) == ["Mark done", "Ask for more time"]
    mark_done(page, row, "Synthetic: printer changes are logged.")
    expect(row).to_contain_text("Done, to verify")
    assert controls(row) == [], "the person of a done action cannot verify it"

    # The CAPA's owner reads what was done and does not verify it: a reason is required and the
    # chosen result stays.
    sign_in_fresh(page, "demo_client_services", demo)
    open_plan(page, plan)
    if size == NARROW:
        check(page, "CAPA page with an action to verify", problems)
    use(plan_row(page, FIRST), "Verify")
    dialog = dialog_of(page)
    expect(dialog).to_contain_text("Synthetic: printer changes are logged.")
    dialog.get_by_label(NOT_VERIFIED, exact=True).check()
    fill_signature(dialog, "demo_client_services", demo.password)
    dialog.get_by_role("button", name="Record verification", exact=True).click()
    expect(dialog.get_by_label(NOT_VERIFIED, exact=True)).to_be_checked()
    expect(dialog).to_contain_text("Why it is not verified is required.")
    expect(plan_row(page, FIRST)).to_contain_text("Done, to verify")
    field(dialog, "What was checked, or why it is not verified").fill(
        "Synthetic: the log has no entry for the second printer."
    )
    fill_signature(dialog, "demo_client_services", demo.password)
    dialog.get_by_role("button", name="Record verification", exact=True).click()
    expect(page.get_by_text("Verification recorded.")).to_be_visible()
    row = plan_row(page, FIRST)
    expect(row).to_contain_text("Not verified")
    expect(row).to_contain_text("Synthetic: the log has no entry for the second printer.")
    expect(row).not_to_contain_text("Done, to verify")

    # Its person reads the reason under the action and marks it done again.
    sign_in_fresh(page, "demo_technical", demo)
    open_plan(page, plan)
    row = plan_row(page, FIRST)
    expect(row).to_contain_text("Not verified")
    expect(row).to_contain_text("the log has no entry for the second printer")
    mark_done(page, row, "Synthetic: the second printer's changes are logged too.")
    expect(plan_row(page, FIRST)).to_contain_text("Done, to verify")

    # A supervisor finds it in the actions list's To verify view, and verifies it.
    sign_in_fresh(page, "demo_supervisor", demo)
    to_verify = action_list_rows(page, "verify")
    expect(to_verify.filter(has_text=FIRST)).to_have_count(1)
    open_plan(page, plan)
    use(plan_row(page, FIRST), "Verify")
    dialog = dialog_of(page)
    dialog.get_by_label(VERIFIED, exact=True).check()
    field(dialog, "What was checked, or why it is not verified").fill(
        "Synthetic: read both log entries."
    )
    fill_signature(dialog, "demo_supervisor", demo.password)
    dialog.get_by_role("button", name="Record verification", exact=True).click()
    expect(page.get_by_text("Verification recorded.")).to_be_visible()
    row = plan_row(page, FIRST)
    expect(row.get_by_text("Verified", exact=True)).to_be_visible()
    expect(row).to_contain_text("Synthetic: read both log entries.")
    assert controls(row) == []
    if size == NARROW:
        check(page, "CAPA page with a verified action", problems)
    expect(action_list_rows(page, "verify").filter(has_text=FIRST)).to_have_count(0)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("size", SIZES)
def test_more_time_is_asked_granted_and_then_refused(page: Page, demo: Lab, plan, size):
    from nonconformance.models import CapaAction

    page.set_viewport_size(size)
    problems = []
    first_due = CapaAction.objects.get(capa=plan, description=FIRST).due_on
    granted_due, refused_due = iso(14), iso(30)
    sign_in(page, "demo_technical", demo.password)
    open_plan(page, plan)
    use(plan_row(page, FIRST), "Ask for more time")
    dialog = dialog_of(page)
    field(dialog, "New due date").fill(granted_due)
    field(dialog, "Reason").fill("Synthetic: the second printer arrives late.")
    dialog.get_by_role("button", name="Ask for more time", exact=True).click()
    expect(page.get_by_text("More time asked for. A supervisor decides.")).to_be_visible()
    row = plan_row(page, FIRST)
    expect(row).to_contain_text("More time asked")
    expect(row).to_contain_text(granted_due)
    assert "Ask for more time" not in controls(row), "one request waits at a time"
    expect(extension_row(page, FIRST)).to_contain_text("Waiting for a decision")
    expect(extension_row(page, FIRST).get_by_role("link", name="Decide", exact=True)).to_have_count(
        0
    )
    if size == NARROW:
        check(page, "CAPA page with more time asked", problems)

    # The actions list's More time asked view lists it, and not the action nobody asked about.
    shown = action_list_rows(page, "extension")
    expect(shown.filter(has_text=FIRST)).to_have_count(1)
    expect(shown.filter(has_text=FIRST)).to_contain_text("More time asked")
    expect(shown.filter(has_text=SECOND)).to_have_count(0)

    # A supervisor who did not ask opens Decide on more time from the More time panel.
    sign_in_fresh(page, "demo_supervisor", demo)
    open_plan(page, plan)
    extension_row(page, FIRST).get_by_role("link", name="Decide", exact=True).click()
    dialog = dialog_of(page)
    expect(dialog).to_contain_text("Synthetic: the second printer arrives late.")
    dialog.locator("[name=note]").fill("Allow time for the printer to arrive.")
    dialog.get_by_label(GRANT, exact=True).check()
    dialog.get_by_role("button", name="Record decision", exact=True).click()
    expect(page.get_by_text("Decision recorded.")).to_be_visible()
    row = plan_row(page, FIRST)
    expect(row).to_contain_text(granted_due)
    expect(row).to_contain_text(f"Extended 1 time, first due {first_due.isoformat()}")
    expect(row).not_to_contain_text("More time asked")
    expect(extension_row(page, FIRST)).to_contain_text("Granted")
    expect(action_list_rows(page, "extension").filter(has_text=FIRST)).to_have_count(0)

    # A second request is refused: the note is required, the due date stays, and the refused
    # request stays listed beside the granted one.
    sign_in_fresh(page, "demo_technical", demo)
    open_plan(page, plan)
    use(plan_row(page, FIRST), "Ask for more time")
    dialog = dialog_of(page)
    field(dialog, "New due date").fill(refused_due)
    field(dialog, "Reason").fill("Synthetic: still waiting for the printer.")
    dialog.get_by_role("button", name="Ask for more time", exact=True).click()
    expect(page.get_by_text("More time asked for. A supervisor decides.")).to_be_visible()
    sign_in_fresh(page, "demo_supervisor", demo)
    open_plan(page, plan)
    extension_row(page, "Waiting for a decision").get_by_role(
        "link", name="Decide", exact=True
    ).click()
    dialog = dialog_of(page)
    dialog.get_by_label(REFUSE, exact=True).check()
    dialog.get_by_role("button", name="Record decision", exact=True).click()
    expect(dialog.get_by_label(REFUSE, exact=True)).to_be_checked()
    expect(dialog).to_contain_text("This field is required.")
    field(dialog, "Reason").fill("Synthetic: order the printer now, the date stands.")
    dialog.get_by_role("button", name="Record decision", exact=True).click()
    expect(page.get_by_text("Decision recorded.")).to_be_visible()
    row = plan_row(page, FIRST)
    expect(row).to_contain_text(granted_due)
    expect(row).not_to_contain_text(refused_due)
    expect(row).to_contain_text("Extended 1 time")
    expect(extension_row(page, FIRST)).to_have_count(2)
    refused = extension_row(page, "Refused")
    expect(refused).to_have_count(1)
    expect(refused).to_contain_text("order the printer now")
    if size == NARROW:
        check(page, "CAPA page with a granted and a refused request", problems)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
    assert not problems, "\n".join(problems)


def test_a_refused_request_for_more_time_keeps_the_typing(page: Page, demo: Lab, plan):
    sign_in(page, "demo_technical", demo.password)
    open_plan(page, plan)
    use(plan_row(page, FIRST), "Ask for more time")
    dialog = dialog_of(page)
    # A date that is not after the due date, with a reason: refused, and the reason stays.
    field(dialog, "New due date").fill(iso(3))
    field(dialog, "Reason").fill("Synthetic: kept after the refusal.")
    dialog.get_by_role("button", name="Ask for more time", exact=True).click()
    expect(dialog).to_contain_text("Choose a date after its due date")
    expect(field(dialog, "Reason")).to_have_value("Synthetic: kept after the refusal.")
    expect(field(dialog, "New due date")).to_have_value(iso(3))
    expect(page.get_by_text("More time asked for.")).to_have_count(0)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_the_forms_work_as_full_pages_without_script(browser, live_server, demo: Lab, plan):
    """With script off, the same address shows the form as a page and saving returns to the CAPA."""
    from nonconformance.models import CapaAction

    action = CapaAction.objects.get(capa=plan, description=SECOND)
    context = browser.new_context(base_url=live_server.url, java_script_enabled=False)
    try:
        page = context.new_page()
        page.set_default_timeout(10_000)
        sign_in(page, "demo_technical", demo.password)
        page.goto(f"/quality/capas/{plan.pk}/actions/{action.pk}/more-time/")
        expect(page.get_by_role("heading", level=1)).to_contain_text("Ask for more time")
        expect(page.locator("#vr-form-dialog")).to_be_hidden()
        field(page, "New due date").fill(iso(40))
        field(page, "Reason").fill("Synthetic: asked on the full page.")
        page.get_by_role("button", name="Ask for more time", exact=True).click()
        expect(page.get_by_text("More time asked for. A supervisor decides.")).to_be_visible()
        expect(plan_row(page, SECOND)).to_contain_text("More time asked")
    finally:
        context.close()
