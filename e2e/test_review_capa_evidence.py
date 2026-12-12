"""CAPA evidence through the operator pages, closing preview and signed disclosure."""

import pytest
from django.urls import reverse
from helpers import sign_in
from playwright.sync_api import expect
from test_capa import dialog_of
from test_capa_evidence import add_file, add_record, evidence_row, open_plan, the_action
from test_capa_evidence import plan as plan
from test_review_signed_closing import open_full_page, overview, panel_disclosure, sign
from test_review_signed_closing_verify import check_contents_fit

from accounts.models import User
from core import signoffs
from core.models import SignOff
from links.models import ExternalSystem
from nonconformance import capa_services

pytestmark = pytest.mark.django_db(transaction=True)


def actor(role):
    return User.objects.get(username=f"demo_{role}")


def change(operation, capa, *, role=None, **values):
    if role is None:
        role = (
            "supervisor"
            if operation
            in {
                capa_services.verify_action,
                capa_services.approve_plan,
                capa_services.decide_extension,
            }
            else "admin"
        )
    capa.refresh_from_db()
    return operation(actor=actor(role), capa=capa, expected_revision=capa.revision, **values)


def finish(capa, action):
    change(capa_services.finish_action, capa, role="technical", action=action, note="Checked.")


def ready_to_close(capa, action):
    change(
        capa_services.verify_action,
        capa,
        note="The evidence confirms completion.",
        action=action,
        result="verified",
    )
    change(
        capa_services.change_status,
        capa,
        reason="Move to the next stage of the investigation.",
        status="effectiveness_check",
    )
    change(capa_services.record_effectiveness, capa, result="effective", note="Checks passed.")


def test_orders_with_distinct_numbering_schemes_remain_distinguishable(page, plan, demo):
    action = the_action(plan)
    number = "ORDER-REVIEW-36"
    system = ExternalSystem.objects.get(key="lis")
    for scheme in ("Packing desk", "Shipping desk"):
        change(
            capa_services.link_evidence_record,
            plan,
            reason="Include the supporting record.",
            action=action,
            system=system,
            record_type="order",
            identifier_scheme=scheme,
            identifier=number,
        )
    finish(plan, action)

    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("nonconformance:capa-action-verify", args=[plan.pk, action.pk]))
    verify = dialog_of(page)
    listed = verify.locator("dd li").filter(has_text=number)
    expect(listed).to_have_count(2)
    on_verify = listed.all_inner_texts()

    ready_to_close(plan, action)
    page.goto(reverse("nonconformance:capa-close", args=[plan.pk]))
    form = dialog_of(page)
    lines = form.locator("li li").filter(has_text=number)
    expect(lines).to_have_count(2)
    on_close = lines.all_inner_texts()
    sign(form, "Both orders reviewed.", demo.password)
    archived = panel_disclosure(overview(page), 1)
    lines = archived.locator("li li").filter(has_text=number)
    expect(lines).to_have_count(2)
    on_archive = lines.all_inner_texts()

    signed = signoffs.signed(SignOff.objects.get(pk=plan.closings.get().sign_off_id))
    records = signed["record"]["actions"][0]["evidence"]["records"]
    assert len(records) == 2
    identical = {
        "Verify": on_verify[0] == on_verify[1],
        "What you sign": on_close[0] == on_close[1],
        "What was signed": on_archive[0] == on_archive[1],
        "Stored records": records[0] == records[1],
    }
    assert not any(identical.values()), identical


def test_capa_history_names_the_record_type_for_link_and_removal(page, plan, demo):
    row = add_record(plan)
    change(capa_services.unlink_evidence_record, plan, evidence_link=row, reason="Wrong shipment.")
    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    entries = page.locator(".vr-history-item")
    titles = ("Record linked as evidence", "Evidence record removed")
    history = {title: entries.filter(has_text=title).inner_text() for title in titles}
    assert "Wrong shipment." in history[titles[1]]
    assert all("Order" in text for text in history.values()), history


def test_long_action_text_can_be_identified_from_both_evidence_tables(page, plan, demo):
    row = add_record(plan)
    action = the_action(plan)
    description = (
        "Check the complete packing list against the shipping manifest at each handover. " * 3
        + "Include the late collection."
    )
    change(
        capa_services.update_action,
        plan,
        action=action,
        kind=action.kind,
        description=description,
        owner=action.owner,
        due_on=action.due_on,
        done_when=action.done_when,
        reason="Specify which collections count.",
    )
    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    caparow = page.locator("table[aria-labelledby=evidence-heading] tbody tr")

    def full_text_available(cell):
        if description in cell.aria_snapshot():
            return True
        titles = cell.evaluate(
            "el => [el, ...el.querySelectorAll('[title]')].map(item => item.title)"
        )
        return description in titles

    available = {"CAPA Evidence": full_text_available(caparow.get_by_role("rowheader"))}
    caparow.get_by_role("link", name=row.link.display_label, exact=True).click()
    panel = page.get_by_role("heading", name="CAPA evidence").locator("xpath=ancestor::section[1]")
    available["Link's CAPA evidence"] = full_text_available(panel.get_by_role("cell").first)
    assert all(available.values()), available


def test_several_files_and_records_on_forms_and_signed_closing(page, plan, demo, view):
    action = the_action(plan)
    active = add_file(plan, name="batch" + "b" * 130 + ".txt", description="Evening handover")
    withdrawn = add_file(plan, name="day-handover.txt", description="Day handover")
    first = add_record(plan, identifier="ORDER-36", label="Packing" + "P" * 100)
    second = add_record(plan, identifier="ORDER-37", label="Shipping checklist")
    change(
        capa_services.withdraw_evidence_file,
        plan,
        evidence_file=withdrawn,
        reason="Superseded scan.",
    )
    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    row = evidence_row(page)
    for text in (active.original_name, withdrawn.original_name, "Superseded scan.", "Withdrawn"):
        expect(row).to_contain_text(text)
    for evidence in (first, second):
        expect(
            row.get_by_role("link", name=evidence.link.display_label, exact=True)
        ).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)

    base = "nonconformance:capa-"
    paths = {
        "evidence-add": (action.pk, "Add evidence files"),
        "evidence-link": (action.pk, "Link a record as evidence"),
        "evidence-unlink": (first.pk, "Remove linked record"),
        "evidence-withdraw": (active.pk, "Withdraw evidence file"),
        "action-done": (action.pk, "Mark done"),
    }
    for route, (pk, title) in paths.items():
        open_full_page(page, reverse(base + route, args=[plan.pk, pk]))
        expect(page.get_by_role("heading", level=1)).to_contain_text(title)
        check_contents_fit(page.locator("main dl").first, view.viewport["width"])
        if route in ("evidence-add", "evidence-link", "action-done"):
            facts = page.locator("main dl").first
            expect(facts.locator("li")).to_have_count(4)
            expect(facts).to_contain_text(active.original_name)
            expect(facts).to_contain_text(first.link.display_label)
            expect(facts).to_contain_text("Withdrawn")
    finish(plan, action)
    ready_to_close(plan, action)
    open_full_page(page, reverse(base + "close", args=[plan.pk]))
    preview = page.get_by_role("group", name="What you sign")
    lines = preview.locator("li li").all_inner_texts()
    assert len(lines) == 4
    assert active.original_name in lines[0] and active.sha256 in lines[0]
    assert withdrawn.original_name in lines[1] and "withdrawn" in lines[1]
    assert first.link.display_label in lines[2] and second.link.display_label in lines[3]
    check_contents_fit(preview, view.viewport["width"])
    sign(page, "Checks complete.", demo.password)
    archive = panel_disclosure(overview(page), 1)
    assert archive.locator("li li").all_inner_texts() == lines
    check_contents_fit(archive, view.viewport["width"])


def test_keyboard_user_can_remove_or_keep_a_chosen_file(page, plan, demo):
    from helpers import field

    from nonconformance.models import CapaEvidenceFile

    sign_in(page, "demo_technical", demo.password)
    open_plan(page, plan)
    add = evidence_row(page).get_by_role("link", name="Add files to this action")
    add.focus()
    page.keyboard.press("Enter")
    dialog = dialog_of(page)
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(add).to_be_focused()
    page.keyboard.press("Enter")
    dialog = dialog_of(page)
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    files = dialog.locator("input[type=file]")
    chosen = {"name": "handover.txt", "mimeType": "text/plain", "buffer": b"Day shift handover."}
    remove = dialog.get_by_role("button", name="Remove handover.txt")
    for remove_it in (True, False):
        expect(files).to_be_focused()
        with page.expect_file_chooser() as pick:
            page.keyboard.press("Enter")
        pick.value.set_files(chosen)
        expect(remove).to_be_visible()
        page.keyboard.press("Tab")
        expect(remove).to_be_focused()
        if remove_it:
            page.keyboard.press("Enter")
            expect(remove).to_have_count(0)
    page.keyboard.press("Tab")
    expect(field(dialog, "Description")).to_be_focused()
    page.keyboard.type("Handover log")
    page.keyboard.press("Tab")
    expect(dialog.get_by_role("combobox", name="Insert a saved reason")).to_be_focused()
    page.keyboard.press("Tab")
    expect(field(dialog, "Reason")).to_be_focused()
    page.keyboard.type("Keep the handover record with the action.")
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Shift+Tab")
    expect(field(dialog, "Description")).to_be_focused()
    page.keyboard.press("Enter")
    expect(dialog).to_be_hidden()
    assert CapaEvidenceFile.objects.get(action__capa=plan).description == "Handover log"
