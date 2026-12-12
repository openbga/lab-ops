"""Independent browser checks of CAPA planning, both signing surfaces and recorded checks."""

# The independent review's journeys of the planned effectiveness check (rounds 1-5), named to sort
# last as e2e/test_workflow_capa_effectiveness_check.py explains.

import json
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import contrast_failures, field, sign_in, theme_samples
from playwright.sync_api import expect
from signing_helpers import fill_signature
from test_capa import dialog_of
from test_phone_layout import check
from test_workflow_capa_effectiveness_check import (
    WHAT,
    approve,
    change,
    open_capa,
    panel_of,
    plan,
    reach_check,
    ready,
)
from test_workflow_capa_effectiveness_check import capa as capa

from core.models import SignOff
from nonconformance import capa_services
from nonconformance.models import CapaClosing, PlanApproval

pytestmark = pytest.mark.django_db(transaction=True)

PLANNED = "Compare receiving records. " + "SyntheticManifestReference" * 30
EARLIER_NOTE = "Missing receipt. " + "EarlierManifestReference" * 30
CURRENT_NOTE = "All receipts matched. " + "CurrentManifestReference" * 30


def route(view_name, record):
    return reverse(f"nonconformance:{view_name}", args=[record.pk])


def assert_layout(page, surface, view):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(surface).to_be_visible()
    assert surface.evaluate("e => e.scrollWidth <= e.clientWidth"), surface.inner_text()[:90]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    if view.phone:
        issues = []
        check(page, "CAPA", issues)
        assert not issues, "\n".join(issues)
    assert not contrast_failures(theme_samples(page))


def test_planning_full_page_and_dialog_and_opened_signed_approval(page, demo, capa, view):
    today = timezone.localdate().isoformat()
    sign_in(page, "demo_client_services", demo.password)
    open_capa(page, capa)
    panel = panel_of(page)
    expect(panel).to_contain_text("Not planned yet")
    expect(panel).to_contain_text("Not checked yet")
    assert_layout(page, panel, view)
    panel.get_by_role("link", name="Plan check", exact=True).click()
    dialog = ready(dialog_of(page))
    field(dialog, "What will be checked").fill(PLANNED)
    assert_layout(page, dialog.locator(".modal-body"), view)

    # Load the server's full form without its dialog enhancement. Other scripts, including
    # the one that applies the selected theme, still run.
    full = page.context.new_page()
    full.route("**/js/form-dialog.js", lambda request: request.fulfill(status=200, body=""))
    full.emulate_media(color_scheme=view.theme)
    full.set_viewport_size(view.viewport)
    assert full.goto(route("capa-check-plan", capa)).ok
    main = full.get_by_role("main")
    expect(main.get_by_role("heading", level=1)).to_have_text("Plan effectiveness check")
    field(main, "What will be checked").fill(PLANNED)
    field(main, "Can be done from").fill(today)
    assert_layout(full, main, view)
    main.locator("[name=reason]").fill("Confirm the revised procedure works.")
    main.get_by_role("button", name="Save planned check").click()
    expect(panel_of(full).get_by_text(PLANNED, exact=True)).to_be_visible()
    assert_layout(full, panel_of(full), view)

    change(capa_services.submit_plan, capa, note="The proposed plan is ready for review.")
    from test_capa import sign_in_fresh

    sign_in_fresh(full, "demo_supervisor", demo)
    assert full.goto(route("capa-approve", capa)).ok
    what = full.get_by_role("group", name="What you sign")
    expect(what.get_by_text(PLANNED, exact=True)).to_be_visible()
    expect(what.get_by_text(today, exact=True)).to_be_visible()
    assert_layout(full, what, view)
    fill_signature(main, "demo_supervisor", demo.password)
    main.locator("[name=reason]").fill("The proposal addresses the recorded cause.")
    main.get_by_role("button", name="Sign approval").click()
    disclosure = full.locator("section[aria-labelledby=approvals-heading] details")
    disclosure.locator("summary").click()
    expect(disclosure.get_by_text(PLANNED, exact=True)).to_be_visible()
    expect(disclosure.get_by_text(today, exact=True)).to_be_visible()
    assert_layout(full, disclosure, view)
    signed = json.loads(
        SignOff.objects.get(pk=PlanApproval.objects.get(capa=capa).sign_off_id).content
    )
    assert signed["record"]["effectiveness_check"] == {"what": PLANNED, "from": today}
    full.close()


def test_closing_with_two_rounds_shows_the_same_checks_before_and_after_signing(
    page, demo, capa, view, monkeypatch
):
    earlier = timezone.now() - timedelta(days=2)
    with monkeypatch.context() as clock:
        clock.setattr(timezone, "now", lambda: earlier)
        reach_check(capa)
        change(capa_services.record_effectiveness, capa, result="not_effective", note=EARLIER_NOTE)
    today = timezone.localdate().isoformat()
    plan(capa, what=PLANNED, day=today, reason="Use the follow-up receipts.")
    approve(capa)
    change(
        capa_services.change_status,
        capa,
        reason="Move to the next stage of the investigation.",
        status="effectiveness_check",
    )
    change(capa_services.record_effectiveness, capa, result="effective", note=CURRENT_NOTE)

    sign_in(page, "demo_supervisor", demo.password)
    open_capa(page, capa)
    panel = panel_of(page)
    expect(panel.get_by_role("heading", level=3)).to_have_text(
        ["Check 2: effective", "Check 1: not effective"]
    )
    for number, expected_plan, note in ((2, PLANNED, CURRENT_NOTE), (1, WHAT, EARLIER_NOTE)):
        row = panel.locator(f"section[aria-labelledby=check-{number}]")
        expect(row).to_contain_text(expected_plan)
        expect(row.get_by_text(note, exact=True)).to_be_visible()
        assert_layout(page, row, view)
    expect(panel.get_by_text("Effective, check 2", exact=True)).to_be_visible()

    page.get_by_role("link", name="Close CAPA", exact=True).click()
    dialog = ready(dialog_of(page))
    facts = dialog.get_by_role("group", name="What you sign")
    expect(facts.get_by_text(PLANNED, exact=True)).to_be_visible()
    expect(facts.get_by_text(today, exact=True)).to_be_visible()
    expect(facts.get_by_text(CURRENT_NOTE, exact=True)).to_be_visible()
    earlier_list = facts.get_by_role("heading", name="Earlier checks (1)").locator("+ ul")
    expect(earlier_list).to_contain_text("Check 1, plan revision 1: not effective")
    expect(earlier_list.get_by_text(EARLIER_NOTE, exact=True)).to_be_visible()
    reviewed = earlier_list.inner_text()
    assert_layout(page, facts, view)

    field(dialog, "Closing note").fill("The synthetic follow-up matched.")
    fill_signature(dialog, "demo_supervisor", demo.password)
    dialog.get_by_role("button", name="Sign and close").click()
    signed_panel = page.locator("section[aria-labelledby=closing-heading]")
    disclosure = signed_panel.locator("details").filter(has_text="What was signed")
    disclosure.locator("summary").click()
    expect(disclosure.get_by_text(PLANNED, exact=True)).to_be_visible()
    expect(disclosure.get_by_text(today, exact=True)).to_be_visible()
    expect(disclosure.get_by_text(CURRENT_NOTE, exact=True)).to_be_visible()
    prior = disclosure.get_by_role("heading", name="Earlier checks (1)").locator("+ ul")
    expect(prior.get_by_text(EARLIER_NOTE, exact=True)).to_be_visible()
    assert prior.inner_text() == reviewed
    assert_layout(page, disclosure, view)
    signed = json.loads(
        SignOff.objects.get(pk=CapaClosing.objects.get(capa=capa).sign_off_id).content
    )["record"]
    assert signed["planned_check"] == {"what": PLANNED, "from": today}
    assert signed["effectiveness"]["note"] == CURRENT_NOTE
    assert [(row["number"], row["note"]) for row in signed["earlier_checks"]] == [(1, EARLIER_NOTE)]


@pytest.mark.parametrize("scripts", [True, False], ids=["dialog", "full-page"])
def test_a_2000_character_multiline_check_can_be_saved(
    scripts, page, browser, demo, capa, live_server
):
    """The same visible text at the documented limit fits both form surfaces."""
    from nonconformance.models import Capa

    value = ("Review synthetic receiving logs.\n" + "Compare each manifest to its receipt. " * 65)[
        :1999
    ] + "."
    assert len(value) == 2000 and "\n" in value
    sign_in(page, "demo_supervisor", demo.password)
    with browser.new_context(
        base_url=live_server.url,
        storage_state=page.context.storage_state(),
        java_script_enabled=scripts,
    ) as session:
        tab = session.new_page()
        path = route("capa-check-plan", capa)
        assert tab.goto(path).ok
        surface = ready(dialog_of(tab)) if scripts else tab.get_by_role("main")
        textarea = field(surface, "What will be checked")
        textarea.fill(value)
        field(surface, "Can be done from").fill(timezone.localdate().isoformat())
        assert textarea.evaluate("e => e.validity.valid && e.value.length === e.maxLength")
        with tab.expect_response(
            lambda response: response.request.method == "POST" and response.url.endswith(path)
        ):
            surface.locator("[name=reason]").fill("Confirm the revised procedure works.")
            surface.get_by_role("button", name="Save planned check").click()
        saved = Capa.objects.get(pk=capa.pk)
        assert saved.check_plan.replace("\r\n", "\n") == value, (
            surface.inner_text() if not saved.check_plan else saved.check_plan
        )
