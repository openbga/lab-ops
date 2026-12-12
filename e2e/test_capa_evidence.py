"""Evidence on a CAPA action, in the browser on the demonstration laboratory (on a phone and a
desktop, in both themes): the action's own person adds a file and links a record in the form dialog
and marks the action done, the CAPA's owner reads the evidence on the Verify form, downloads the
file and verifies; a supervisor withdraws a file and a person without that role sees only its name;
a linked record is removed with a reason; a long file name and record label do not make a phone
page scroll sideways; and the Add files form is completed with the keyboard."""

import re
from datetime import timedelta

import pytest
from conftest import DESKTOP, NARROW, Lab, View
from django.utils import timezone
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect
from signing_helpers import fill_signature
from test_capa import dialog_of, plan_row, sign_in_fresh
from test_capa_verification import use
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

SIZES = [pytest.param(DESKTOP, id="desktop"), pytest.param(NARROW, id="phone")]
THEMES = [pytest.param("light", id="light"), pytest.param("dark", id="dark")]
TITLE = "Synthetic: evidence journey CAPA"
ACTION = "Synthetic: train the night shift on the revised label check."
CONTENT = b"Synthetic training sheet: six signatures.\n"
FILE_NAME = "synthetic-training-sheet.txt"
FILE_DESCRIPTION = "Synthetic signed training sheet, night shift"
RECORD_ID = "ORD-TEST-000555"
RECORD_LABEL = "Synthetic training order"
LONG_NAME = "synthetic-" + "very-long-file-name-without-a-break-" * 4 + "end.txt"
LONG_LABEL = "Synthetic-" + "unbroken-record-label-" * 5


@pytest.fixture
def plan(demo: Lab):
    """Client services owns the CAPA. A supervisor approves the administrator's plan
    with a single action assigned to technical staff."""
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
    return fresh(capa)


def the_action(plan):
    from nonconformance.models import CapaAction

    return CapaAction.objects.get(capa=plan, description=ACTION)


def add_file(plan, name=FILE_NAME, description=FILE_DESCRIPTION):
    """A file added through the service, by the action's person."""
    from accounts.models import User
    from attachments.inspection import inspect_bytes
    from nonconformance import capa_services as service
    from nonconformance.models import CapaEvidenceFile

    plan.refresh_from_db()
    service.add_evidence_files(
        reason="Document the completed work.",
        actor=User.objects.get(username="demo_technical"),
        capa=plan,
        expected_revision=plan.revision,
        action=the_action(plan),
        description=description,
        files=[inspect_bytes(name, CONTENT)],
    )
    return CapaEvidenceFile.objects.get(action__capa=plan, original_name=name)


def add_record(plan, identifier=RECORD_ID, label=RECORD_LABEL):
    """A record linked through the service, by the action's person."""
    from accounts.models import User
    from links.models import ExternalSystem
    from nonconformance import capa_services as service
    from nonconformance.models import CapaEvidenceLink

    plan.refresh_from_db()
    service.link_evidence_record(
        reason="Include the supporting record.",
        actor=User.objects.get(username="demo_technical"),
        capa=plan,
        expected_revision=plan.revision,
        action=the_action(plan),
        system=ExternalSystem.objects.get(key="lis"),
        record_type="order",
        identifier=identifier,
        display_label=label,
    )
    return CapaEvidenceLink.objects.get(action__capa=plan, link__identifier=identifier)


def open_plan(page: Page, capa):
    page.goto(f"/quality/capas/{capa.pk}/")
    expect(page.get_by_role("heading", level=1)).to_contain_text(TITLE)
    expect(page.locator("#evidence-heading")).to_be_visible()


def evidence_row(page: Page):
    return page.locator("table[aria-labelledby=evidence-heading] tbody tr").filter(has_text=ACTION)


def no_overflow(page: Page, where: str):
    problems = []
    check(page, where, problems)
    assert not problems, "\n".join(problems)


def shot(page: Page, name: str):
    page.screenshot(path=f"/tmp/labops-cae-run/shots/{name}.png", full_page=True)


def test_the_person_adds_evidence_the_owner_reads_it_downloads_it_and_verifies(
    page: Page, demo: Lab, plan, view: View
):
    from nonconformance.models import CapaEvidenceFile, CapaEvidenceLink

    problems = []
    sign_in(page, "demo_technical", demo.password)
    open_plan(page, plan)
    expect(evidence_row(page)).to_contain_text("None")

    # A file: nothing is saved without a description or a file.
    evidence_row(page).get_by_role("link", name=re.compile("^Add files")).click()
    dialog = dialog_of(page)
    chosen = {"name": FILE_NAME, "mimeType": "text/plain", "buffer": CONTENT}
    dialog.locator("input[type=file]").set_input_files(chosen)
    dialog.get_by_role("button", name="Add files", exact=True).click()
    expect(dialog).to_contain_text("This field is required.")
    assert not CapaEvidenceFile.objects.filter(action__capa=plan).exists()
    dialog.locator("input[type=file]").set_input_files(chosen)
    field(dialog, "Description").fill(FILE_DESCRIPTION)
    dialog.locator("[name=reason]").fill("Record the supporting evidence.")
    dialog.get_by_role("button", name="Add files", exact=True).click()
    expect(page.get_by_text("Saved to the action's evidence.")).to_be_visible()
    row = evidence_row(page)
    expect(row).to_contain_text(FILE_NAME)
    expect(row).to_contain_text(FILE_DESCRIPTION)
    expect(row).to_contain_text(re.compile(r"Added \d{4}-\d{2}-\d{2} by"))
    expect(row.get_by_role("link", name=re.compile("^Withdraw"))).to_have_count(0)
    stored = CapaEvidenceFile.objects.get(action__capa=plan)
    assert stored.added_by.username == "demo_technical"

    # A record in another system.
    row.get_by_role("link", name=re.compile("^Link a record")).click()
    dialog = dialog_of(page)
    dialog.get_by_role("button", name="Link record", exact=True).click()
    expect(dialog).to_contain_text("required")
    pick(field(dialog, "System"), index=1)
    pick(field(dialog, "Record type"), label="Order")
    field(dialog, "Identifier").fill(RECORD_ID)
    field(dialog, "Label").fill(RECORD_LABEL)
    dialog.locator("[name=reason]").fill("This record supports the investigation.")
    dialog.get_by_role("button", name="Link record", exact=True).click()
    expect(page.get_by_text("Record linked to the action's evidence.")).to_be_visible()
    row = evidence_row(page)
    expect(row.get_by_role("link", name=RECORD_LABEL, exact=True)).to_have_count(1)
    expect(row).to_contain_text("Order in ")
    expect(row).to_contain_text(RECORD_ID)
    assert CapaEvidenceLink.objects.filter(action__capa=plan, removed_at__isnull=True).count() == 1
    if view.phone:
        check(page, "CAPA page with evidence", problems)

    # Mark done: the form shows the evidence so far.
    use(plan_row(page, ACTION), "Mark done")
    dialog = dialog_of(page)
    expect(dialog).to_contain_text(FILE_NAME)
    expect(dialog).to_contain_text(RECORD_LABEL)
    field(dialog, "What was done").fill("Synthetic: six people trained.")
    dialog.get_by_role("button", name="Mark done", exact=True).click()
    expect(page.get_by_text("Action marked done.")).to_be_visible()
    expect(plan_row(page, ACTION)).to_contain_text("Done, to verify")
    # A done action still takes evidence.
    expect(evidence_row(page).get_by_role("link", name=re.compile("^Add files"))).to_have_count(1)

    # The CAPA's owner opens Verify, sees the evidence there and downloads the file.
    sign_in_fresh(page, "demo_client_services", demo)
    open_plan(page, plan)
    if view.phone:
        check(page, "CAPA page of the owner with evidence", problems)
    use(plan_row(page, ACTION), "Verify")
    dialog = dialog_of(page)
    expect(dialog).to_contain_text(FILE_NAME)
    expect(dialog).to_contain_text(FILE_DESCRIPTION)
    expect(dialog).to_contain_text(RECORD_LABEL)
    with page.expect_download() as download:
        dialog.get_by_role("link", name=re.compile(f"^{re.escape(FILE_NAME)}")).click()
    assert download.value.suggested_filename == f"{plan.number}-evidence-{stored.pk}.txt"
    assert re.fullmatch(r"CAPA-\d+-evidence-\d+\.txt", download.value.suggested_filename), (
        download.value.suggested_filename
    )
    expect(dialog).to_be_visible()
    dialog.get_by_label("Verified: it was done as planned", exact=True).check()
    field(dialog, "What was checked, or why it is not verified").fill(
        "Synthetic: read the training sheet."
    )
    fill_signature(dialog, "demo_client_services", demo.password)
    dialog.get_by_role("button", name="Record verification", exact=True).click()
    expect(page.get_by_text("Verification recorded.")).to_be_visible()
    expect(plan_row(page, ACTION).get_by_text("Verified", exact=True)).to_be_visible()
    row = evidence_row(page)
    expect(row).to_contain_text(FILE_NAME)
    # A verified action's evidence stays listed, with nothing to add.
    expect(
        row.get_by_role("link", name=re.compile("^(Add files|Link a record|Remove)"))
    ).to_have_count(0)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("size", SIZES)
def test_a_supervisor_withdraws_a_file_with_a_reason_and_others_see_only_its_name(
    page: Page, demo: Lab, plan, size
):
    from nonconformance.models import CapaEvidenceFile

    stored = add_file(plan)
    page.set_viewport_size(size)
    problems = []
    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    row = evidence_row(page)
    expect(page.get_by_role("link", name="Who downloaded its evidence")).to_have_count(1)
    row.get_by_role("link", name=re.compile("^Withdraw")).click()
    dialog = dialog_of(page)
    submit = dialog.get_by_role("button", name="Withdraw file", exact=True)
    submit.click()
    expect(dialog).to_contain_text("required")
    if size == NARROW:
        check(page, "withdraw evidence dialog", problems)
    field(dialog, "Reason").fill("Synthetic: it names a person.")
    submit.click()
    expect(page.get_by_text("File withdrawn.")).to_be_visible()
    row = evidence_row(page)
    expect(row).to_contain_text("Withdrawn")
    expect(row).to_contain_text("Synthetic: it names a person.")
    expect(row.get_by_role("link", name=re.compile("^Withdraw"))).to_have_count(0)
    # A supervisor can still download it.
    with page.expect_download() as download:
        row.get_by_role("link", name=re.compile(f"^{re.escape(FILE_NAME)}")).click()
    assert download.value.suggested_filename == f"{plan.number}-evidence-{stored.pk}.txt"
    assert CapaEvidenceFile.objects.get(pk=stored.pk).withdrawn_at is not None
    if size == NARROW:
        check(page, "CAPA page with a withdrawn file", problems)

    # The person (not a supervisor) reads its name and the reason, with no link.
    sign_in_fresh(page, "demo_technical", demo)
    open_plan(page, plan)
    row = evidence_row(page)
    expect(row).to_contain_text(FILE_NAME)
    expect(row).to_contain_text("Withdrawn")
    expect(row).to_contain_text("Synthetic: it names a person.")
    expect(row.get_by_role("link", name=re.compile(re.escape(FILE_NAME)))).to_have_count(0)
    expect(page.get_by_role("link", name="Who downloaded its evidence")).to_have_count(0)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("size", SIZES)
def test_a_linked_record_is_removed_with_a_reason(page: Page, demo: Lab, plan, size):
    from nonconformance.models import CapaEvidenceLink

    add_record(plan)
    page.set_viewport_size(size)
    problems = []
    sign_in(page, "demo_technical", demo.password)
    open_plan(page, plan)
    row = evidence_row(page)
    expect(row).to_contain_text(RECORD_LABEL)
    row.get_by_role("link", name=re.compile("^Remove")).click()
    dialog = dialog_of(page)
    submit = dialog.get_by_role("button", name="Remove record", exact=True)
    submit.click()
    expect(dialog).to_contain_text("required")
    assert CapaEvidenceLink.objects.filter(action__capa=plan, removed_at__isnull=True).count() == 1
    if size == NARROW:
        check(page, "remove linked record dialog", problems)
    field(dialog, "Reason").fill("Synthetic: linked to the wrong action.")
    submit.click()
    expect(page.get_by_text("Linked record removed from the action's evidence.")).to_be_visible()
    row = evidence_row(page)
    expect(row).not_to_contain_text(RECORD_LABEL)
    expect(row.get_by_role("link", name=re.compile("^Remove"))).to_have_count(0)
    removed = CapaEvidenceLink.objects.get(action__capa=plan)
    assert removed.removed_at is not None
    assert removed.removal_reason == "Synthetic: linked to the wrong action."
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("theme", THEMES)
def test_a_long_file_name_and_record_label_do_not_make_a_phone_scroll_sideways(
    page: Page, demo: Lab, plan, theme
):
    add_file(plan, name=LONG_NAME)
    add_record(plan, label=LONG_LABEL)
    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme=theme)
    problems = []
    sign_in(page, "demo_technical", demo.password)
    open_plan(page, plan)
    expect(evidence_row(page)).to_contain_text(LONG_NAME)
    check(page, f"CAPA page with long names ({theme})", problems)
    if problems:
        shot(page, f"overflow-capa-page-{theme}")
    # The forms show the evidence so far above their fields.
    evidence_row(page).get_by_role("link", name=re.compile("^Add files")).click()
    dialog = dialog_of(page)
    expect(dialog).to_contain_text(LONG_NAME)
    form_problems = []
    check(page, f"Add files dialog with long names ({theme})", form_problems)
    if form_problems:
        shot(page, f"overflow-add-files-dialog-{theme}")
    problems += form_problems
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    expect(dialog).to_be_hidden()
    use(plan_row(page, ACTION), "Mark done")
    dialog = dialog_of(page)
    expect(dialog).to_contain_text(LONG_LABEL)
    done_problems = []
    check(page, f"Mark done dialog with long names ({theme})", done_problems)
    if done_problems:
        shot(page, f"overflow-mark-done-dialog-{theme}")
    problems += done_problems
    assert not problems, "\n".join(problems)


def test_the_add_files_form_is_completed_and_submitted_with_the_keyboard(
    page: Page, demo: Lab, plan
):
    from nonconformance.models import CapaEvidenceFile

    page.emulate_media(color_scheme="dark")
    sign_in(page, "demo_technical", demo.password)
    open_plan(page, plan)
    add = evidence_row(page).get_by_role("link", name=re.compile("^Add files"))
    add.focus()
    page.keyboard.press("Tab")  # to the next control, then back: a keyboard focus ring shows
    page.keyboard.press("Shift+Tab")
    expect(add).to_be_focused()
    outline = add.evaluate(
        "el => getComputedStyle(el).outlineStyle + ' ' + getComputedStyle(el).outlineWidth"
    )
    boxshadow = add.evaluate("el => getComputedStyle(el).boxShadow")
    if outline.startswith("none") and boxshadow == "none":
        shot(page, "no-focus-ring-add-files-dark")
    assert not (outline.startswith("none") and boxshadow == "none"), (
        f"no focus indicator on Add files: outline {outline}, shadow {boxshadow}"
    )

    # Escape closes the form and gives the focus back to the control that opened it.
    page.keyboard.press("Enter")
    dialog = dialog_of(page)
    expect(dialog.locator(":focus")).to_have_count(1)  # the focus moved into the form
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(add).to_be_focused()

    page.keyboard.press("Enter")
    dialog = dialog_of(page)
    # Visible is not ready: the dialog's form is inert until it has loaded.
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    files = dialog.locator("input[type=file]")
    files.focus()
    files.set_input_files({"name": FILE_NAME, "mimeType": "text/plain", "buffer": CONTENT})
    remove = dialog.get_by_role("button", name=f"Remove {FILE_NAME}")
    expect(remove).to_be_visible()
    page.keyboard.press("Tab")  # the chosen file's own Remove button comes first
    expect(remove).to_be_focused()
    page.keyboard.press("Tab")
    expect(field(dialog, "Description")).to_be_focused()
    page.keyboard.type(FILE_DESCRIPTION)
    page.keyboard.press("Tab")
    picker = dialog.get_by_role("combobox", name="Insert a saved reason")
    expect(picker).to_be_focused()
    page.keyboard.press("Tab")
    expect(field(dialog, "Reason")).to_be_focused()
    page.keyboard.type("Keep the inspection log with the action.")
    page.keyboard.press("Shift+Tab")
    expect(picker).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(field(dialog, "Description")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_text("Saved to the action's evidence.")).to_be_visible()
    assert (
        CapaEvidenceFile.objects.filter(action__capa=plan, description=FILE_DESCRIPTION).count()
        == 1
    )
    expect(evidence_row(page)).to_contain_text(FILE_NAME)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
