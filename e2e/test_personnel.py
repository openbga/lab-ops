"""Personnel records through administrator, supervisor and staff sign-ins."""

import re
import secrets
from datetime import timedelta
from pathlib import Path

import pytest
from django.urls import reverse
from helpers import field, make_user, pick, sign_in, sign_out
from playwright.sync_api import Page, expect
from test_documentation import help_article, open_help

from attachments.inspection import inspect_bytes
from core.lookups import staff_label
from core.models import LabModule
from documents.sample import text_pdf
from documents.services import create_document, laboratory_today
from documents.tests.conftest import grant
from documents.tests.test_reviews import in_effect
from teams.models import Team
from training.competence.services import grant_authorization, record_assessment
from training.personnel import services
from training.services import create_record

pytestmark = pytest.mark.django_db(transaction=True)
CREDENTIAL = "Dispatch coordination certificate"
POSITION = "Dispatch coordinator position description"
TRAINING = "Service desk handover"
COMPETENCY = "Handoff checklist"
TASK = "Route service callbacks"
ISSUER = "Example Service Training Centre"
ORIGINAL_FILE = text_pdf(["Synthetic credential, first copy"])
CORRECTED_FILE = text_pdf(["Synthetic credential, corrected copy"])


@pytest.fixture
def personnel_lab(settings, page: Page):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    page.set_default_navigation_timeout(30_000)
    page.set_default_timeout(15_000)
    expect.set_options(timeout=15_000)
    password = secrets.token_urlsafe(24)
    admin = grant(make_user("personnel_admin", password, "admin"), "approve_procedures")
    supervisor = make_user("personnel_lead", password, "supervisor")
    colleague = make_user("personnel_other_lead", password, "supervisor")
    staff = make_user("personnel_worker", password, "technical")
    LabModule.objects.bulk_create(
        [LabModule(key=key, is_enabled=True) for key in ("training", "documents")]
    )
    day = laboratory_today()
    document = create_document(
        actor=supervisor,
        number="POL-197",
        title=POSITION,
        doc_type="procedure",
        owner_team=Team.objects.create(name="Service dispatch", slug="service-dispatch"),
    )
    version = in_effect(
        supervisor,
        admin,
        document,
        inspect_bytes("position.pdf", text_pdf([POSITION, "Synthetic example"])),
        day=day,
    )
    create_record(
        actor=supervisor,
        kind="general",
        topic=TRAINING,
        completed_on=day,
        method="Desk exercise",
        trainer="Alex Example",
        attendees=[staff],
    )
    record_assessment(
        actor=supervisor,
        person=staff,
        area=COMPETENCY,
        assessed_on=day,
        assessor="Alex Example",
        assessor_role="Supervisor",
        outcome="pass",
        repeat_months=6,
        elements=[{"name": "Log a handoff", "assessed_on": day, "method": "Desk exercise"}],
    )
    grant_authorization(
        actor=supervisor, person=staff, task=TASK, granted_on=day, authorizer="Alex Example"
    )
    return password, admin, supervisor, colleague, staff, version, day


def _go_to_training(page, *, phone=False):
    nav = page.locator("#vr-nav")
    if phone:
        page.get_by_role("button", name="Menu", exact=True).click()
        expect(nav).to_be_focused()
    nav.get_by_role("link", name="Training", exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text("Training")


def _open_person(page, person):
    _go_to_training(page)
    page.get_by_role("main").get_by_role("link", name="People", exact=True).click()
    page.get_by_role("link", name=person.get_full_name(), exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(person.get_full_name())


def _dialog(page, action):
    page.get_by_role("link", name=action, exact=True).press("Enter")
    dialog = page.get_by_role("dialog", name=action, exact=True)
    expect(dialog).to_be_visible()
    return dialog


def _upload(dialog, payload, name):
    dialog.locator("input[type=file]").set_input_files(
        {"name": name, "mimeType": "application/pdf", "buffer": payload}
    )


def _download(page, link, payload):
    with page.expect_download() as pending:
        link.click()
    download = pending.value
    assert re.fullmatch(r"credential-\d+-file-\d+\.pdf", download.suggested_filename)
    assert download.path().read_bytes() == payload


def _check_layout(page, theme):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
    overflow = page.locator(
        "html, main .vr-table-wrap:visible, .modal.show .modal-body"
    ).evaluate_all(
        """elements => elements.filter(el => el.scrollWidth > el.clientWidth + 1)
            .map(el => [el.querySelector('table')?.getAttribute('aria-label') || el.className,
                el.scrollWidth, el.clientWidth])"""
    )
    assert not overflow, (
        f"Horizontal overflow at {page.viewport_size['width']}px in {theme}: {overflow}"
    )


def _capture(page, pytestconfig, subject, *, full_page):
    if directory := pytestconfig.getoption("--screenshots-dir"):
        output = Path(directory)
        output.mkdir(parents=True, exist_ok=True)
        original = page.viewport_size
        try:
            for theme in ("light", "dark"):
                page.emulate_media(color_scheme=theme)
                for width in (360, 430, 1280):
                    page.set_viewport_size({"width": width, "height": 900})
                    _check_layout(page, theme)
                    page.screenshot(
                        path=output / f"{subject}-{width}-{theme}.png", full_page=full_page
                    )
        finally:
            page.set_viewport_size(original)
            page.emulate_media(color_scheme="light")


def test_assignment_credential_correction_and_supervisor_scope(
    page: Page, personnel_lab, pytestconfig
):
    password, admin, supervisor, colleague, staff, version, day = personnel_lab
    page.set_viewport_size({"width": 1280, "height": 900})
    sign_in(page, admin.username, password)
    _open_person(page, staff)
    person_url = page.url
    main = page.get_by_role("main")
    dialog = _dialog(page, "Edit supervisor")
    expect(field(dialog, "Supervisor")).to_be_focused()
    pick(field(dialog, "Supervisor"), label=staff_label(supervisor))
    field(dialog, "Reason").fill("Named for the dispatch team.")
    dialog.get_by_role("button", name="Save supervisor", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(main.get_by_text(staff_label(supervisor), exact=True)).to_be_visible()
    sign_out(page)

    sign_in(page, supervisor.username, password)
    _open_person(page, staff)
    expect(main.get_by_role("link", name="Edit supervisor", exact=True)).to_have_count(0)
    dialog = _dialog(page, "Edit position description")
    expect(field(dialog, "Document version")).to_be_focused()
    field(dialog, "Reason").fill("Linked the position held by the dispatcher.")
    pick(
        field(dialog, "Document version"),
        label=f"{version.document.number} · version {version.label} · {POSITION}",
    )
    dialog.get_by_role("button", name="Save position description", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(main.get_by_role("link", name=re.compile(re.escape(POSITION)))).to_be_visible()

    dialog = _dialog(page, "Add credential")
    expect(field(dialog, "Type")).to_be_focused()
    expect(dialog.locator('[aria-invalid="true"]')).to_have_count(0)
    pick(field(dialog, "Type"), label="Certification")
    field(dialog, "Name").fill(CREDENTIAL)
    field(dialog, "Issuer").fill(ISSUER)
    field(dialog, "Credential number").fill("EX-042")
    issued = day - timedelta(days=30)
    field(dialog, "Issued on").fill(issued.isoformat())
    field(dialog, "Valid until").fill((issued - timedelta(days=1)).isoformat())
    submit = dialog.get_by_role("button", name="Add credential", exact=True)
    submit.press("Enter")
    expect(field(dialog, "Valid until")).to_have_attribute("aria-invalid", "true")
    expect(field(dialog, "Valid until")).to_be_focused()
    expect(field(dialog, "Name")).to_have_value(CREDENTIAL)
    field(dialog, "Valid until").fill((day + timedelta(days=25)).isoformat())
    _upload(dialog, ORIGINAL_FILE, "original-private-name.pdf")
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("heading", level=1)).to_contain_text(CREDENTIAL)
    credential_url = page.url
    link = main.get_by_role("link", name="Download file", exact=True)
    first_file_url = link.get_attribute("href")
    assert first_file_url
    _download(page, link, ORIGINAL_FILE)
    expect(main.get_by_text("original-private-name.pdf", exact=False)).to_have_count(0)

    dialog = _dialog(page, "Correct credential")
    expect(field(dialog, "Credential number")).to_have_value("EX-042")
    _check_layout(page, "light")
    _capture(page, pytestconfig, "credential-correction", full_page=False)
    field(dialog, "Credential number").fill("EX-043")
    field(dialog, "Correction reason").fill("Use the number on the corrected certificate.")
    _upload(dialog, CORRECTED_FILE, "corrected-private-name.pdf")
    dialog.get_by_role("button", name="Save correction", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(main.get_by_text("EX-043", exact=True)).to_be_visible()
    expect(main).not_to_contain_text("corrected-private-name.pdf")
    _download(page, link, CORRECTED_FILE)
    evidence = main.get_by_role("table", name="Evidence history", exact=True)
    earlier = evidence.get_by_role("row").filter(has_text="Earlier").get_by_role("link")
    expect(earlier).to_have_attribute("href", first_file_url)
    _download(page, earlier, ORIGINAL_FILE)
    main.get_by_role("link", name="Record history", exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Record history")
    history_url = page.url
    pick(field(page, "Earlier revision"), label="Revision 1")
    main.get_by_role("button", name="Compare", exact=True).click()
    comparison = main.get_by_role("region", name="Revision comparison")
    expect(comparison).to_contain_text("EX-042")
    expect(comparison).to_contain_text("EX-043")

    page.goto(person_url)
    expect(main.get_by_text(CREDENTIAL, exact=False)).to_be_visible()
    _check_layout(page, "light")
    _capture(page, pytestconfig, "personnel", full_page=True)
    open_help(page)
    expect(help_article(page)).to_have_attribute("data-vr-documentation-id", "training-person")
    if directory := pytestconfig.getoption("--screenshots-dir"):
        page.screenshot(path=Path(directory) / "personnel-help-1280-light.png")
    page.get_by_role("button", name="Close documentation", exact=True).click()
    assert not page.console_errors
    sign_out(page)

    sign_in(page, colleague.username, password)
    _open_person(page, staff)
    expect(main.get_by_text(TRAINING, exact=True)).to_be_visible()
    expect(
        main.get_by_role("link", name="Competency and task authorization", exact=True)
    ).to_be_visible()
    for panel in ("Personnel", "Credentials"):
        expect(main.get_by_role("heading", name=panel, exact=True)).to_have_count(0)
    for private in (CREDENTIAL, POSITION, supervisor.get_full_name()):
        expect(main).not_to_contain_text(private)
    for path in (credential_url, first_file_url, history_url):
        assert page.request.get(path).status in (403, 404)


def test_staff_training_landing_shows_own_personnel_record_on_phone(page: Page, personnel_lab):
    password, admin, supervisor, _, staff, version, day = personnel_lab
    assignment = services.set_supervisor(
        actor=admin, person=staff, expected_revision=0, supervisor=supervisor, reason="Named lead."
    )
    services.set_position(
        actor=supervisor,
        person=staff,
        expected_revision=assignment.revision,
        version=version,
        reason="Assigned dispatch position.",
    )
    due = day + timedelta(days=25)
    credential = services.add_credential(
        actor=supervisor,
        person=staff,
        kind="certification",
        name=CREDENTIAL,
        issuer=ISSUER,
        identifier="EX-042",
        issued_on=day - timedelta(days=30),
        valid_until=due,
        files=(inspect_bytes("evidence.pdf", ORIGINAL_FILE),),
    )
    page.set_viewport_size({"width": 360, "height": 820})
    page.emulate_media(color_scheme="dark")
    sign_in(page, staff.username, password)
    _go_to_training(page, phone=True)
    main = page.get_by_role("main")
    expect(main.get_by_text(staff_label(supervisor), exact=True)).to_be_visible()
    expect(main.get_by_role("link", name=re.compile(re.escape(POSITION)))).to_be_visible()
    for activity in (TRAINING, COMPETENCY, TASK):
        expect(main.get_by_text(activity, exact=True)).to_be_visible()
    for register in ("All assessments", "All task authorizations"):
        expect(main.get_by_role("link", name=register, exact=True)).to_be_visible()
    row = main.get_by_role("row").filter(has_text=CREDENTIAL)
    expect(row).to_contain_text(due.isoformat())
    expect(main.get_by_role("link", name="Add credential", exact=True)).to_have_count(0)
    _check_layout(page, "dark")

    row.get_by_role("link", name=CREDENTIAL, exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1)).to_contain_text(CREDENTIAL)
    _check_layout(page, "dark")
    _download(page, main.get_by_role("link", name="Download file", exact=True), ORIGINAL_FILE)
    expect(main.get_by_role("link", name="Correct credential", exact=True)).to_have_count(0)
    assert page.request.get(
        reverse("training:personnel:edit", args=[staff.pk, credential.pk])
    ).status in (403, 404)
    assert not page.console_errors
