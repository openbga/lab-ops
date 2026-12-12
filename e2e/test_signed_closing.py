"""Closing a CAPA and a nonconformance is a signature, in the browser on the demonstration
laboratory (on a phone and a desktop): a supervisor who is not the owner reads what is signed in
the form dialog, is refused a wrong password with the closing note kept, signs with the password,
reads the signed closing with its checksum on the record, and after a reopening sees it kept as
"reopened afterwards". The closing page fits a phone in the dark theme and works as a full page
without script."""

import re
from datetime import timedelta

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
CAPA_TITLE = "Synthetic: signed closing CAPA"
ACTION = "Synthetic: log every label printer change."
NC_TITLE = "Synthetic: signed closing record"
NOTE = "Synthetic: closed after reading everything."
SIGN_PASSWORD_ERROR = "Incorrect password."


@pytest.fixture
def ready_capa(demo: Lab):
    """A CAPA in Effectiveness check with its one action verified and an effective check, owned
    by client services (the supervisor who closes it is not the owner)."""
    from accounts.models import User
    from nonconformance import capa_services as service

    admin = User.objects.get(username="demo_admin")
    owner = User.objects.get(username="demo_client_services")
    person = User.objects.get(username="demo_technical")

    def fresh(capa):
        return type(capa).objects.get(pk=capa.pk)

    capa = service.raise_capa(
        actor=admin, title=CAPA_TITLE, problem="Synthetic problem.", origin="trend", owner=owner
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
    service.add_action(
        reason="Address the cause found in the review.",
        actor=admin,
        capa=capa,
        expected_revision=fresh(capa).revision,
        kind="corrective",
        description=ACTION,
        owner=person,
        due_on=timezone.localdate() + timedelta(days=7),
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
    from nonconformance.models import CapaAction

    action = CapaAction.objects.get(capa=capa, description=ACTION)
    service.finish_action(
        actor=person,
        capa=fresh(capa),
        expected_revision=fresh(capa).revision,
        action=action,
        note="Synthetic: printer changes are logged.",
    )
    service.verify_action(
        note="The evidence confirms completion.",
        actor=owner,
        capa=fresh(capa),
        expected_revision=fresh(capa).revision,
        action=CapaAction.objects.get(pk=action.pk),
        result="verified",
    )
    service.change_status(
        reason="Move to the next stage of the investigation.",
        actor=admin,
        capa=fresh(capa),
        expected_revision=fresh(capa).revision,
        status="effectiveness_check",
    )
    service.record_effectiveness(
        actor=admin,
        capa=fresh(capa),
        expected_revision=fresh(capa).revision,
        result="effective",
        note="Synthetic: no printer change went unlogged for a month.",
    )
    return fresh(capa)


@pytest.fixture
def ready_nc(demo: Lab):
    """A nonconformance in Verification with an effectiveness check that allows closing and its
    CAPA decision, owned by client services."""
    from accounts.models import User
    from nonconformance import capa_services, services
    from nonconformance.models import Status

    admin = User.objects.get(username="demo_admin")
    owner = User.objects.get(username="demo_client_services")
    nc = services.raise_nonconformance(
        actor=admin,
        owner=owner,
        title=NC_TITLE,
        description="Synthetic description.",
        source="internal",
        severity="minor",
    )
    nc = services.change_status(
        reason="Move to the next stage of the investigation.",
        actor=owner,
        nc=nc,
        expected_revision=nc.revision,
        status=Status.VERIFICATION,
    )
    nc = services.record_impact(
        reason="Document the results review.",
        actor=owner,
        nc=nc,
        expected_revision=nc.revision,
        impact="not_applicable",
        impact_assessment="Synthetic.",
    )
    nc = services.record_effectiveness(
        actor=owner,
        nc=nc,
        expected_revision=nc.revision,
        result="no_action_needed",
        note="Synthetic: effectiveness check.",
    )
    nc = capa_services.record_no_capa(
        actor=admin, nc=nc, expected_revision=nc.revision, note="Synthetic: a one-off."
    ).nonconformance
    nc.refresh_from_db()
    return nc


def sign_and_close(page: Page, dialog, flash, password):
    """A wrong password is refused on its field with the closing note kept; the right one signs."""
    note = field(dialog, "Closing note")
    note.fill(NOTE)
    sign = dialog.get_by_role("button", name="Sign and close", exact=True)
    sign.click()
    expect(dialog).to_contain_text("Enter your password to sign this closing.")
    expect(note).to_have_value(NOTE)
    fill_signature(dialog, "demo_supervisor", "not-the-password-" + password[:4])
    sign.click()
    expect(dialog).to_contain_text(SIGN_PASSWORD_ERROR)
    expect(field(dialog, "Closing note")).to_have_value(NOTE)
    expect(field(dialog, "Your password")).to_have_value("")
    fill_signature(dialog, "demo_supervisor", password)
    sign.click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(flash)).to_be_visible()


def read_signed_closing(page: Page, *, reopened: bool):
    panel = page.locator("#closing-heading").locator("xpath=ancestor::section[1]")
    heading = "Signed closing 1, reopened afterwards" if reopened else "Signed closing 1"
    expect(panel.get_by_role("heading", name=heading, exact=True)).to_be_visible()
    if not reopened:
        expect(panel).to_contain_text("Closed and signed by")
        expect(panel).to_contain_text("Demo Supervisor")
        expect(panel).to_contain_text("meaning Approved")
        checksum = panel.locator("dd", has_text=re.compile(r"^[0-9a-f]{64}$"))
        expect(checksum).to_have_count(1)
        expect(panel).to_contain_text("Checksum (SHA-256)")
        expect(panel).to_contain_text(NOTE)
    return panel


def open_signed(panel):
    details = panel.locator("details").first
    details.locator("summary").click()
    expect(details).to_have_attribute("open", "")
    return details


def reopen(page: Page, link, submit):
    page.get_by_role("link", name=link, exact=True).click()
    dialog = dialog_of(page)
    field(dialog, "Reason").fill("Synthetic: the check was wrong.")
    dialog.get_by_role("button", name=submit, exact=True).click()
    expect(dialog).to_be_hidden()


@pytest.mark.parametrize("size", SIZES)
def test_a_supervisor_signs_the_closing_of_a_capa(page: Page, demo: Lab, ready_capa, size):
    from nonconformance.models import Capa, CapaClosing

    page.set_viewport_size(size)
    problems = []
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/quality/capas/{ready_capa.pk}/")
    expect(page.get_by_role("heading", level=1)).to_contain_text(CAPA_TITLE)
    page.get_by_role("link", name="Close CAPA", exact=True).click()
    dialog = dialog_of(page)
    expect(dialog).to_contain_text("What you sign")
    expect(dialog).to_contain_text("Signed closing")
    expect(dialog).to_contain_text(ACTION)
    expect(dialog).to_contain_text("Effectiveness check")
    expect(dialog).to_contain_text("no printer change went unlogged for a month")
    if size == NARROW:
        check(page, "CAPA closing dialog", problems)
    sign_and_close(page, dialog, "CAPA closed and signed.", demo.password)
    assert CapaClosing.objects.filter(capa=ready_capa).count() == 1
    assert Capa.objects.get(pk=ready_capa.pk).status == "closed"

    panel = read_signed_closing(page, reopened=False)
    details = open_signed(panel)
    expect(details).to_contain_text(ACTION)
    expect(details).to_contain_text("Effectiveness check")
    if size == NARROW:
        check(page, "CAPA page with a signed closing", problems)

    reopen(page, "Reopen CAPA", "Reopen CAPA")
    read_signed_closing(page, reopened=True)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("size", SIZES)
def test_a_supervisor_signs_the_closing_of_a_nonconformance(page: Page, demo: Lab, ready_nc, size):
    from nonconformance.models import Nonconformance, NonconformanceClosing

    page.set_viewport_size(size)
    problems = []
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/quality/nonconformances/{ready_nc.pk}/")
    expect(page.get_by_role("heading", level=1)).to_contain_text(NC_TITLE)
    page.get_by_role("link", name="Close nonconformance", exact=True).click()
    dialog = dialog_of(page)
    expect(dialog).to_contain_text("What you sign")
    expect(dialog).to_contain_text("Signed closing")
    expect(dialog).to_contain_text("Synthetic: effectiveness check.")
    if size == NARROW:
        check(page, "Nonconformance closing dialog", problems)
    sign_and_close(page, dialog, "Nonconformance closed and signed.", demo.password)
    assert NonconformanceClosing.objects.filter(nonconformance=ready_nc).count() == 1
    assert Nonconformance.objects.get(pk=ready_nc.pk).status == "closed"

    panel = read_signed_closing(page, reopened=False)
    details = open_signed(panel)
    expect(details).to_contain_text("Synthetic: effectiveness check.")
    if size == NARROW:
        check(page, "Nonconformance page with a signed closing", problems)

    reopen(page, "Reopen nonconformance", "Reopen nonconformance")
    read_signed_closing(page, reopened=True)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
    assert not problems, "\n".join(problems)


def test_the_closing_page_fits_a_phone_in_the_dark_theme(
    page: Page, demo: Lab, ready_capa, ready_nc
):
    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme="dark")
    problems = []
    sign_in(page, "demo_supervisor", demo.password)
    for url, title in (
        (f"/quality/capas/{ready_capa.pk}/close/", "Close CAPA"),
        (f"/quality/nonconformances/{ready_nc.pk}/close/", "Close nonconformance"),
    ):
        page.goto(url)
        expect(page.get_by_text("What you sign", exact=True)).to_be_visible()
        field(page, "Closing note").fill("Synthetic: a closing note long enough to wrap " * 4)
        check(page, f"{title} page in the dark theme", problems)
    assert not problems, "\n".join(problems)


def test_the_closing_works_as_a_full_page_without_script(
    browser, live_server, demo: Lab, ready_capa
):
    """With script off, the same address shows the form as a page; a wrong password keeps the
    note, and the right one signs and returns to the CAPA."""
    context = browser.new_context(base_url=live_server.url, java_script_enabled=False)
    try:
        page = context.new_page()
        page.set_default_timeout(10_000)
        sign_in(page, "demo_supervisor", demo.password)
        page.goto(f"/quality/capas/{ready_capa.pk}/close/")
        expect(page.get_by_role("heading", level=1)).to_contain_text("Close CAPA")
        expect(page.locator("#vr-form-dialog")).to_be_hidden()
        expect(page.get_by_text("What you sign", exact=True)).to_be_visible()
        field(page, "Closing note").fill(NOTE)
        fill_signature(page, "demo_supervisor", "not-the-password-" + demo.password[:4])
        page.get_by_role("button", name="Sign and close", exact=True).click()
        expect(page.get_by_text(SIGN_PASSWORD_ERROR)).to_be_visible()
        expect(field(page, "Closing note")).to_have_value(NOTE)
        fill_signature(page, "demo_supervisor", demo.password)
        page.get_by_role("button", name="Sign and close", exact=True).click()
        expect(page.get_by_text("CAPA closed and signed.")).to_be_visible()
        read_signed_closing(page, reopened=False)
    finally:
        context.close()
