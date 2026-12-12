"""CAPA records in the browser, on the demonstration laboratory: the owner builds a plan and sends
it for approval, a supervisor signs it with a password, the owner works the actions (on a phone and
a desktop); a non-supervisor owner is not offered the approval and a change to an approved action
reopens the plan; a nonconformance records that no CAPA is needed or opens a CAPA; the laboratory's
CAPA lists; and the two lists of CAPAs and of their actions."""

import re
from datetime import timedelta

import pytest
from conftest import DESKTOP, NARROW, Lab
from django.utils import timezone
from helpers import field, grid_search, pick, sign_in
from playwright.sync_api import Page, expect
from signing_helpers import fill_signature
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

SIZES = [pytest.param(DESKTOP, id="desktop"), pytest.param(NARROW, id="phone")]
SEAL = "Refrigerator door seals wear out before the yearly service"
COURIER = "Courier pickup changes reach the laboratory"


def capa_named(title):
    """A demonstration CAPA by its title (numbers come from a sequence a test database does not
    restart)."""
    from nonconformance.models import Capa

    return Capa.objects.get(title=title)


def open_capa(page: Page, title):
    page.goto(f"/quality/capas/{capa_named(title).pk}/")
    expect(page.get_by_role("heading", level=1)).to_contain_text(title)


def sign_in_fresh(page: Page, username: str, demo: Lab):
    page.wait_for_load_state("networkidle")
    page.context.clear_cookies()  # the account menu is in the drawer on a phone
    sign_in(page, username, demo.password)


def dialog_of(page: Page):
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    return dialog


def plan_row(page: Page, text):
    return page.locator("table[aria-labelledby=plan-heading] tbody tr").filter(has_text=text)


def row_action(row, name):
    row.get_by_role("button", name=re.compile("^Actions")).click()
    row.get_by_role("link", name=name, exact=True).click()


def tomorrow():
    return (timezone.localdate() + timedelta(days=9)).isoformat()


@pytest.mark.parametrize("size", SIZES)
def test_the_owner_plans_a_supervisor_signs_and_the_owner_works_the_actions(
    page: Page, demo: Lab, size
):
    from nonconformance.models import CapaAction, PlanApproval

    page.set_viewport_size(size)
    problems = []  # phone layout findings, asserted at the end so the journey runs to its end
    sign_in(page, "demo_technical", demo.password)
    page.goto("/quality/nonconformances/")
    page.get_by_role("link", name="CAPAs", exact=True).first.click()
    page.get_by_role("row").filter(has_text=SEAL).get_by_role("link").first.click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(SEAL)
    expect(page.get_by_text("Investigating", exact=True).first).to_be_visible()

    # Add a corrective action in the dialog.
    page.get_by_role("link", name="Add action", exact=True).click()
    dialog = dialog_of(page)
    add = dialog.get_by_role("button", name="Add action", exact=True)
    add.click()
    expect(dialog).to_contain_text("required")
    dialog.get_by_label("Corrective action", exact=True).check()
    field(dialog, "Action").fill("Synthetic: log every seal replacement.")
    pick(field(dialog, "Person"), label="Demo Technical staff (demo_technical)")
    field(dialog, "Due date").fill(tomorrow())
    dialog.locator("[name=reason]").fill("Keep a record of every replacement.")
    field(dialog, "What will show it is done").fill("Synthetic: the log has an entry per seal.")
    add.click()
    expect(page.get_by_text("Action added. It opens when the plan is approved.")).to_be_visible()
    expect(plan_row(page, "log every seal replacement")).to_contain_text("Waiting for approval")
    if size == NARROW:
        check(page, "CAPA page with a plan", problems)

    # Send the plan for approval.
    page.get_by_role("link", name="Send plan for approval", exact=True).click()
    dialog = dialog_of(page)
    dialog.locator("[name=note]").fill("The plan is ready for review.")
    dialog.get_by_role("button", name="Send for approval", exact=True).click()
    expect(page.get_by_text("Plan sent for approval.")).to_be_visible()
    expect(page.get_by_text("Plan approval", exact=True).first).to_be_visible()
    expect(page.get_by_role("link", name="Add action", exact=True)).to_have_count(0)

    # The supervisor reads what it signs; a wrong password signs nothing; the right one signs.
    sign_in_fresh(page, "demo_supervisor", demo)
    open_capa(page, SEAL)
    page.get_by_role("link", name="Approve plan", exact=True).click()
    dialog = dialog_of(page)
    expect(dialog).to_contain_text("What you sign")
    expect(dialog).to_contain_text("log every seal replacement")
    expect(dialog).to_contain_text("Ask the service company to replace door seals")
    dialog.locator("[name=reason]").fill("The proposed changes address the cause.")
    sign = dialog.get_by_role("button", name="Sign approval", exact=True)
    sign.click()
    expect(dialog).to_contain_text("Enter your password")
    fill_signature(dialog, "demo_supervisor", "not-the-password-" + demo.password[:4])
    sign.click()
    expect(dialog).to_contain_text("Incorrect password.")
    assert not PlanApproval.objects.filter(capa=capa_named(SEAL)).exists()
    fill_signature(dialog, "demo_supervisor", demo.password)
    sign.click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("heading", name="Revision 1")).to_be_visible()
    expect(plan_row(page, "log every seal replacement")).to_contain_text("Open")
    expect(plan_row(page, "Fit door-open alarms")).to_contain_text("Open")
    assert not CapaAction.objects.filter(capa=capa_named(SEAL), state="planned").exists(), (
        "approving opens every action"
    )
    if size == NARROW:
        check(page, "CAPA page with an approved revision", problems)

    # The owner marks an action done.
    sign_in_fresh(page, "demo_technical", demo)
    open_capa(page, SEAL)
    row_action(plan_row(page, "Fit door-open alarms"), "Mark done")
    dialog = dialog_of(page)
    done = dialog.get_by_role("button", name="Mark done", exact=True)
    done.click()
    expect(dialog).to_contain_text("required")
    field(dialog, "What was done").fill("Synthetic: alarms fitted and tested.")
    done.click()
    expect(page.get_by_text("Action marked done.")).to_be_visible()
    expect(plan_row(page, "Fit door-open alarms")).to_contain_text("Done")
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
    assert not problems, "\n".join(problems)


def test_a_non_supervisor_owner_is_not_offered_the_approval_and_a_change_reopens_the_plan(
    page: Page, demo: Lab
):
    sign_in(page, "demo_client_services", demo.password)
    open_capa(page, COURIER)
    expect(page.get_by_role("link", name="Approve plan", exact=True)).to_have_count(0)
    expect(page.get_by_role("heading", name="Revision 1")).to_be_visible()
    expect(page.get_by_text("Plan changed", exact=True)).to_have_count(0)
    row = plan_row(page, "Check pickup times against the delivery log")
    expect(row).to_contain_text("Open")
    row_action(row, "Change action")
    dialog = dialog_of(page)
    save = dialog.get_by_role("button", name="Save changes", exact=True)
    field(dialog, "Action").fill("Check pickup times against the delivery log every two weeks.")
    save.click()
    expect(dialog).to_contain_text("required")  # an approved action's change needs a reason
    field(dialog, "Reason").fill("Synthetic: monthly is too slow to catch a change.")
    save.click()
    expect(page.get_by_text("Action saved.")).to_be_visible()
    expect(page.get_by_text("Plan changed", exact=True)).to_be_visible()
    row = plan_row(page, "every two weeks")
    expect(row).to_contain_text("Waiting for approval")
    expect(page.get_by_role("link", name="Send plan for approval", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Approve plan", exact=True)).to_have_count(0)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_a_nonconformance_records_no_capa_needed_and_starts_a_capa(page: Page, demo: Lab):
    from accounts.models import User
    from nonconformance import services
    from nonconformance.models import Capa, Nonconformance, Status

    sign_in(page, "demo_supervisor", demo.password)
    # An open nonconformance with no CAPA linked and no decision.
    unlinked = (
        Nonconformance.objects.filter(
            status=Status.OPEN, capa_links__isnull=True, capa_decision__isnull=True
        )
        .order_by("pk")
        .first()
    )
    assert unlinked is not None
    page.goto(f"/quality/nonconformances/{unlinked.pk}/")
    capa_panel = page.get_by_role("main")
    expect(capa_panel).to_contain_text("No CAPA linked")
    page.get_by_role("link", name="Record CAPA decision", exact=True).click()
    dialog = dialog_of(page)
    record = dialog.get_by_role("button", name="Record decision", exact=True)
    dialog.get_by_label("No CAPA is needed", exact=True).check()
    record.click()
    expect(dialog).to_contain_text("Say why no CAPA is needed.")
    field(dialog, "Reason").fill("Synthetic: a one-off error, corrected.")
    record.click()
    expect(page.get_by_text("CAPA decision recorded.")).to_be_visible()
    expect(capa_panel).to_contain_text("No CAPA needed")
    expect(capa_panel).to_contain_text("Synthetic: a one-off error, corrected.")

    # Another open nonconformance, raised here: start a CAPA from it.
    other = services.raise_nonconformance(
        actor=User.objects.get(username="demo_supervisor"),
        owner=User.objects.get(username="demo_client_services"),
        title="Synthetic: specimen labels printed from a stale list",
        description="Synthetic.",
        source="internal",
        severity="minor",
    )
    page.goto(f"/quality/nonconformances/{other.pk}/")
    page.get_by_role("link", name="Start a CAPA", exact=True).click()
    dialog = dialog_of(page)
    field(dialog, "Title").fill("Synthetic: a CAPA from a nonconformance")
    field(dialog, "Problem statement").fill("Synthetic: the same error happened twice.")
    dialog.locator("[name=reason]").fill("The issue has occurred repeatedly.")
    dialog.get_by_role("button", name="Start a CAPA", exact=True).click()
    expect(page.get_by_text("CAPA opened and linked to this nonconformance.")).to_be_visible()
    created = Capa.objects.get(title="Synthetic: a CAPA from a nonconformance")
    expect(page).to_have_url(re.compile(rf"/quality/capas/{created.pk}/$"))
    links = page.locator("table[aria-labelledby=nonconformances-heading]")
    expect(links).to_contain_text(other.number)
    expect(links).to_contain_text(other.title)
    page.goto(f"/quality/nonconformances/{other.pk}/")
    expect(page.get_by_role("main")).to_contain_text(created.number)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_a_supervisor_changes_the_capa_lists_and_the_technician_reads_them(page: Page, demo: Lab):
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/quality/capas/")
    page.get_by_role("link", name="CAPA lists", exact=True).click()
    levels = page.get_by_label("Risk levels", exact=True)
    expect(levels).to_have_value("Low\nMedium\nHigh")
    expect(page.get_by_label("Root-cause methods", exact=True)).to_have_value(
        re.compile("Five whys")
    )
    levels.fill("Low\nMedium\nHigh\nCritical")
    page.locator("[name=reason]").fill("Apply the revised procedure.")
    page.get_by_role("button", name="Save lists", exact=True).click()
    expect(page.get_by_text("CAPA lists saved.")).to_be_visible()
    expect(page.get_by_label("Risk levels", exact=True)).to_have_value(
        "Low\nMedium\nHigh\nCritical"
    )

    sign_in_fresh(page, "demo_technical", demo)
    page.goto("/quality/capas/lists/")
    expect(page.get_by_role("heading", name="Risk levels")).to_be_visible()
    expect(page.get_by_role("listitem").filter(has_text=re.compile("^Critical$"))).to_have_count(1)
    expect(page.get_by_role("listitem").filter(has_text="Five whys")).to_have_count(1)
    expect(page.get_by_role("button", name="Save lists")).to_have_count(0)
    expect(page.get_by_text("Supervisors keep these lists.")).to_be_visible()
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_the_lists_show_open_capas_mine_and_open_actions(page: Page, demo: Lab):
    sign_in(page, "demo_technical", demo.password)
    page.goto("/quality/nonconformances/")
    page.get_by_role("link", name="CAPAs", exact=True).first.click()
    expect(page).to_have_url(re.compile(r"/quality/capas/"))
    rows = page.locator("table.vr-table tbody tr")
    expect(rows.filter(has_text=SEAL)).to_have_count(1)
    expect(rows.filter(has_text=COURIER)).to_have_count(1)
    expect(rows.filter(has_text="Implementing")).to_have_count(1)
    expect(rows.filter(has_text="Investigating")).to_have_count(1)
    expect(page.get_by_role("link", name="New CAPA")).to_have_count(0)

    page.goto("/quality/capas/?show=mine")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text(SEAL)
    # The seed's one closed CAPA: the recurrence story's (nonconformance.seed.seed_recurrence).
    page.goto("/quality/capas/?show=closed")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("Collection times on specimen labels")

    # Open actions: the courier plan's approved, unfinished ones.
    page.goto("/quality/capas/actions/")
    action_rows = page.locator("table.vr-table tbody tr")
    expect(action_rows).to_have_count(2)
    expect(action_rows.filter(has_text="Name a courier contact")).to_have_count(1)
    expect(action_rows.filter(has_text="Check pickup times")).to_have_count(1)
    expect(action_rows.filter(has_text="Agree the current afternoon pickup")).to_have_count(0)
    expect(action_rows.filter(has_text="Fit door-open alarms")).to_have_count(0)
    search = grid_search(page, "Filter CAPA actions")
    search.fill("courier")
    search.press("Enter")
    expect(action_rows).to_have_count(1)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
