"""Completed training, independent review, correction and private history in the browser."""

import os
import secrets
from pathlib import Path

import pytest
from conftest import View
from helpers import field, make_user, pick
from playwright.sync_api import Page, expect

from attachments.inspection import inspect_bytes
from core.models import LabModule
from documents.sample import text_pdf
from documents.services import create_document, laboratory_today
from documents.tests.conftest import grant
from documents.tests.test_reading_requests import ack, assign
from documents.tests.test_reviews import in_effect
from teams.models import Team
from training.services import create_record

pytestmark = pytest.mark.django_db(transaction=True)
TOPIC = "Service desk handover"
CORRECTED_TOPIC = "Service desk handover workshop"


@pytest.fixture
def training_lab(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    password = secrets.token_urlsafe(20)
    lead = make_user("training_lead", password, "supervisor")
    worker = make_user("training_staff", password, "technical")
    approver = grant(make_user("training_admin", password, "admin"), "approve_procedures")
    LabModule.objects.bulk_create(
        [LabModule(key=key, is_enabled=True) for key in ("training", "documents")]
    )
    team = Team.objects.create(name="Service desk", slug="service-desk")
    document = create_document(
        actor=lead,
        number="POL-101",
        title="Service desk handbook",
        doc_type="procedure",
        owner_team=team,
    )
    pdf = inspect_bytes("handbook.pdf", text_pdf(["Synthetic service desk handbook"]))
    version = in_effect(lead, approver, document, pdf, day=laboratory_today())
    assign(lead, document, person=worker)
    ack(worker, document, version)
    create_record(
        actor=lead,
        kind="general",
        topic="Handling client feedback",
        completed_on=laboratory_today(),
        method="Meeting",
        trainer="Alex Example",
        attendees=[worker],
    )
    return lead, worker


def _fits(page):
    width, viewport = page.evaluate(
        "() => [document.documentElement.scrollWidth, window.innerWidth]"
    )
    assert width <= viewport
    overflow = page.locator(".vr-form-dialog.show .modal-body").evaluate_all(
        "(bodies) => bodies.map(el => [el.scrollWidth, el.clientWidth])"
    )
    assert all(content <= visible for content, visible in overflow), overflow


def _evidence(page, view, name):
    directory = os.environ.get("TRAINING_EVIDENCE_DIR")
    if directory:
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        suffix = "phone" if view.phone else "desktop"
        page.screenshot(path=path / f"{name}-{view.theme}-{suffix}.png", full_page=True)
    _fits(page)
    if view.phone:
        try:
            for width in (360, 430):
                page.set_viewport_size({**view.viewport, "width": width})
                _fits(page)
        finally:
            page.set_viewport_size(view.viewport)


def _browser_session(context, client, live_server, settings, user):
    client.force_login(user)
    key = settings.SESSION_COOKIE_NAME
    context.clear_cookies()
    context.add_cookies([{"name": key, "value": client.cookies[key].value, "url": live_server.url}])


def test_training_record_to_review_and_correction(
    page: Page, training_lab, view: View, client, live_server, settings
):
    page.set_default_navigation_timeout(45_000)
    page.set_default_timeout(45_000)
    expect.set_options(timeout=45_000)
    lead, worker = training_lab
    _browser_session(page.context, client, live_server, settings, lead)
    page.goto("/training/")
    heading = page.get_by_role("heading", level=1)
    dialog = page.locator("#vr-form-dialog")
    table = page.get_by_role("table", name="Training", exact=True)
    expect(heading).to_have_text("Training")
    expect(table.get_by_text("Handling client feedback")).to_be_visible()
    _evidence(page, view, "records")

    page.get_by_role("link", name="New training record", exact=True).first.click()
    expect(dialog).to_be_visible()
    expect(dialog.get_by_text("Training details", exact=True)).to_be_visible()
    _evidence(page, view, "create")
    dialog.get_by_role("button", name="Help", exact=True).click()
    expect(page.get_by_text("Describe completed training", exact=True)).to_be_visible()
    page.get_by_role("button", name="Close documentation").click()
    field(dialog, "Topic").fill(TOPIC)
    field(dialog, "Completed on").fill(laboratory_today().isoformat())
    field(dialog, "Method").fill("Workshop")
    field(dialog, "Trainer").fill("Jules Example")
    pick(field(dialog, "Staff member"), label=f"{worker.get_full_name()} ({worker.username})")
    dialog.get_by_role("button", name="Add attendee", exact=True).click()
    new_row = dialog.get_by_role("group", name="Attendee 2", exact=True)
    expect(field(new_row, "Staff member")).to_be_focused()
    expect(field(dialog, "Topic")).to_have_value(TOPIC)
    dialog.get_by_role("button", name="Record training", exact=True).click()
    expect(heading).to_have_text(TOPIC)
    expect(page.get_by_text("Training recorded.", exact=True)).to_be_visible()
    url = page.url
    _evidence(page, view, "detail")

    page.get_by_role("link", name="Review training record", exact=True).first.click()
    expect(dialog).to_be_visible()
    _evidence(page, view, "review")
    dialog.get_by_role("button", name="Record review", exact=True).click()
    expect(dialog.get_by_text("This field is required.", exact=True)).to_be_visible()
    expect(field(dialog, "Review note")).to_be_focused()
    field(dialog, "Review note").fill("Checked the attendee list.")
    dialog.get_by_role("button", name="Record review", exact=True).click()
    expect(page.get_by_text("Review recorded.", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Review", exact=False).first).to_be_visible()
    expect(page.get_by_role("link", name="Review training record")).to_have_count(0)

    page.get_by_role("link", name="Correct training record", exact=True).click()
    expect(dialog).to_be_visible()
    _evidence(page, view, "correct")
    field(dialog, "Correction reason").fill("Use the workshop’s full name.")
    field(dialog, "Topic").fill(CORRECTED_TOPIC)
    dialog.get_by_role("button", name="Save correction", exact=True).click()
    expect(heading).to_have_text(CORRECTED_TOPIC)
    expect(page.get_by_text("Correction saved.", exact=True)).to_be_visible()
    history = page.get_by_role("region", name="History")
    expect(history.get_by_text("Revision 1 reviewed", exact=True)).to_be_visible()
    expect(history.get_by_text("Revision 2 corrected", exact=True)).to_be_visible()
    expect(history.locator("del")).to_contain_text(TOPIC)

    page.goto("/training/people/")
    expect(heading).to_have_text("People")
    _evidence(page, view, "people")
    page.get_by_role("link", name=worker.get_full_name(), exact=True).click()
    expect(heading).to_contain_text(worker.get_full_name())
    row = page.get_by_role("row").filter(has_text=CORRECTED_TOPIC)
    expect(row).to_contain_text("Awaiting review")
    _evidence(page, view, "person")
    assert page.console_errors == []

    _browser_session(page.context, client, live_server, settings, worker)
    page.goto("/training/")
    expect(heading).to_have_text("Training")
    acknowledgement = page.get_by_role("row").filter(has_text="POL-101")
    expect(acknowledgement).to_contain_text("Acknowledgement")
    expect(acknowledgement).to_contain_text("Acknowledged")
    expect(page.get_by_role("row").filter(has_text=CORRECTED_TOPIC)).to_be_visible()
    expect(page.get_by_role("link", name=CORRECTED_TOPIC)).to_have_count(0)
    expect(page.get_by_role("link", name="New training record", exact=True)).to_have_count(0)
    expect(page.get_by_text("Checked the attendee list.")).to_have_count(0)
    _evidence(page, view, "my-training")
    assert page.console_errors == []
    assert page.goto(url).status == 403


def test_add_attendee_focuses_the_new_row_on_the_full_page(
    browser, training_lab, client, live_server, settings
):
    lead, _ = training_lab
    context = browser.new_context(java_script_enabled=False, base_url=live_server.url)
    try:
        _browser_session(context, client, live_server, settings, lead)
        page = context.new_page()
        page.set_default_navigation_timeout(45_000)
        page.set_default_timeout(45_000)
        page.goto("/training/new/")
        field(page, "Topic").fill("Service desk handover")
        page.get_by_role("button", name="Add attendee", exact=True).click()
        expect(field(page, "Topic")).to_have_value("Service desk handover")
        row = page.get_by_role("group", name="Attendee 2", exact=True)
        expect(row.get_by_label("Staff member")).to_be_focused()
    finally:
        context.close()


def test_competency_elements_and_separate_task_authorization(
    page: Page, training_lab, view: View, client, live_server, settings
):
    lead, worker = training_lab
    _browser_session(page.context, client, live_server, settings, lead)
    page.goto("/training/")
    _evidence(page, view, "training-links")
    title = "Competency and task authorization"
    page.get_by_role("link", name=title, exact=True).first.click()
    register = page.url
    expect(page.get_by_role("heading", level=1)).to_have_text(title)
    page.get_by_role("link", name="Record assessment", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    colleague = f"{worker.get_full_name()} ({worker.username})"
    pick(field(dialog, "Staff member"), label=colleague)
    today = laboratory_today().isoformat()
    field(dialog, "Area").fill("Dispatch desk")
    field(dialog, "Assessment date").fill(today)
    field(dialog, "Assessor name").fill("Example assessor")
    field(dialog, "Assessor role").fill("Supervisor")
    pick(field(dialog, "Outcome"), label="Pass")
    field(dialog, "Repeat interval").fill("6")
    first = dialog.get_by_role("group", name="Element 1", exact=True)
    field(first, "Element").fill("Log a handoff")
    field(first, "Date").fill(today)
    field(first, "Method").fill("Observation")
    dialog.get_by_role("button", name="Add element", exact=True).click()
    second = dialog.get_by_role("group", name="Element 2", exact=True)
    expect(field(second, "Element")).to_be_focused()
    expect(field(first, "Element")).to_have_value("Log a handoff")
    field(second, "Element").fill("Route a callback")
    field(second, "Date").fill(today)
    field(second, "Method").fill("Desk exercise")
    _evidence(page, view, "assessment-form")
    dialog.get_by_role("button", name="Record assessment", exact=True).click()
    expect(page.get_by_role("link", name="Correct assessment", exact=True).first).to_be_visible()
    expect(page.get_by_text("Route a callback", exact=True).first).to_be_visible()
    _evidence(page, view, "assessment")

    page.goto(register)
    page.get_by_role("link", name="Grant authorization", exact=True).first.click()
    pick(field(dialog, "Staff member"), label=colleague)
    field(dialog, "Task or area").fill("Dispatch handoff")
    field(dialog, "Authorizer name").fill("Example supervisor")
    field(dialog, "Grant date").fill(today)
    dialog.get_by_role("button", name="Grant authorization", exact=True).click()
    page.get_by_role("link", name="Withdraw authorization", exact=True).first.click()
    field(dialog, "Withdrawn by").fill("Example supervisor")
    field(dialog, "Withdrawal date").fill(today)
    field(dialog, "Withdrawal reason").fill("New duties")
    dialog.get_by_role("button", name="Withdraw authorization", exact=True).click()
    expect(page.get_by_role("link", name="Regrant authorization", exact=True).first).to_be_visible()
    _evidence(page, view, "authorization")
    _browser_session(page.context, client, live_server, settings, worker)
    page.goto("/training/")
    page.get_by_role("link", name=title, exact=True).first.click()
    expect(page.get_by_role("link", name="Dispatch handoff", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Dispatch desk", exact=True)).to_be_visible()
    expect(page.get_by_text("Withdrawn", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Grant authorization", exact=True)).to_have_count(0)
    _evidence(page, view, "own-register")
    assert page.console_errors == []
