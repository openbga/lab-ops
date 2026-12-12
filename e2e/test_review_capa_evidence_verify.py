"""Additional browser regression cases for the second CAPA evidence review."""

import re

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from test_capa import dialog_of
from test_capa_evidence import add_record, evidence_row, open_plan, the_action
from test_capa_evidence import plan as plan
from test_documentation import help_article
from test_review_capa_evidence import actor, change, finish, ready_to_close
from test_review_signed_closing import overview, panel_disclosure, sign

from core import signoffs
from core.models import SignOff
from links.models import ExternalSystem
from links.services import create_system
from nonconformance import capa_services
from nonconformance.models import CapaEvidenceFile

pytestmark = pytest.mark.django_db(transaction=True)


def add_order(capa, action, system, scheme, number, label):
    change(
        capa_services.link_evidence_record,
        capa,
        reason="Include the supporting record.",
        action=action,
        system=system,
        record_type="order",
        identifier_scheme=scheme,
        identifier=number,
        display_label=label,
    )


def test_record_identities_survive_detail_mark_done_verify_and_signing(page, plan, demo):
    system = ExternalSystem.objects.get(key="lis")
    action = the_action(plan)
    number = "ORD-27"
    orders = [
        ("Packing register", number),
        ("Shipping register", "Monday handover"),
        ("", "Evening handover"),
    ]
    for scheme, label in orders:
        add_order(plan, action, system, scheme, number, label)
    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    cell = evidence_row(page).get_by_role("cell").nth(1)
    for scheme, label in orders:
        entry = cell.get_by_role("link", name=label, exact=True).locator("..")
        expect(entry).to_contain_text(number)
        expect(entry).to_contain_text(f"Order in {system.name}")
        if scheme:
            expect(entry).to_contain_text(scheme)
    for state in ("done", "verify", "close", "archive"):
        if state == "verify":
            finish(plan, action)
        elif state == "close":
            ready_to_close(plan, action)
        if state == "archive":
            sign(dialog_of(page), "Checked three orders.", demo.password)
            rows = panel_disclosure(overview(page), 1).locator("li li")
        elif state == "close":
            page.goto(reverse("nonconformance:capa-close", args=[plan.pk]))
            rows = dialog_of(page).locator("li li")
        else:
            page.goto(reverse("nonconformance:capa-action-" + state, args=[plan.pk, action.pk]))
            rows = dialog_of(page).locator("dd li")
        # The signing dialog also contains lists in its history and Help panels.
        rows = rows.filter(has_text=f"Identifier: {number}")
        expect(rows).to_have_count(len(orders))
        for i, (scheme, label) in enumerate(orders):
            text = rows.nth(i).inner_text()
            for part in (label, number, "Order", system.name, scheme):
                assert part in text, (state, text, part)
            for other, _ in orders:
                if other and other != scheme:
                    assert other not in text, (state, text, other)
    record = signoffs.signed(SignOff.objects.get(pk=plan.closings.get().sign_off_id))["record"]
    links = record["actions"][0]["evidence"]["records"]
    assert [(r["scheme"], r["identifier"], r["label"]) for r in links] == [
        (scheme, number, label) for scheme, label in orders
    ]


def test_link_form_help_includes_the_identifier_scheme_among_the_signed_facts(page, plan, demo):
    system = ExternalSystem.objects.get(key="lis")
    action = the_action(plan)
    scheme = "Shipping register"
    add_order(plan, action, system, scheme, "ORDER-62", "Pickup manifest")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("nonconformance:capa-evidence-link", args=[plan.pk, action.pk]))
    dialog = dialog_of(page)
    dialog.locator("[data-vr-documentation-toggle]").click()
    article = help_article(page)
    expect(article).to_have_attribute(
        "data-vr-documentation-id", "nonconformance-capa-evidence-link"
    )
    closing = (
        article.locator("dt", has_text=re.compile(r"^Closing$")).locator("+ dd").text_content()
    )
    finish(plan, action)
    ready_to_close(plan, action)
    page.goto(reverse("nonconformance:capa-close", args=[plan.pk]))
    dialog = dialog_of(page)
    expect(dialog.locator("li li").filter(has_text="Pickup manifest")).to_contain_text(scheme)
    sign(dialog, "Reviewed the pickup manifest.", demo.password)
    expect(page.get_by_text("CAPA closed and signed.", exact=True)).to_be_visible()
    actual = signoffs.signed(SignOff.objects.get(pk=plan.closings.get().sign_off_id))["record"]
    assert actual["actions"][0]["evidence"]["records"][0]["scheme"] == scheme
    assert "scheme" in closing.lower(), closing


def test_a_multiline_action_with_an_unbroken_reference_stays_inside_both_evidence_cards(
    page, plan, demo, view
):
    row = add_record(plan)
    action = the_action(plan)
    reference = "QualificationRecord" * 16
    first_line = (
        "Check the route and reconcile all consignments against the dispatch manifest. " * 3
    )
    description = f"{first_line.strip()}\n{reference}"
    change(
        capa_services.update_action,
        plan,
        action=action,
        kind=action.kind,
        description=description,
        owner=action.owner,
        due_on=action.due_on,
        done_when=action.done_when,
        reason="Include the dispatch reference.",
    )
    sign_in(page, "demo_supervisor", demo.password)
    readings = {}
    for width in [390] if view.phone else [1280, view.viewport["width"], 1440]:
        page.set_viewport_size({**view.viewport, "width": width})
        open_plan(page, plan)
        expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
        table = page.get_by_role("table", name="Evidence", exact=True)
        header = table.get_by_role("rowheader")
        assert description in header.inner_text()
        readings["CAPA", width] = table.locator("..").evaluate(
            "el => el.scrollWidth - el.clientWidth"
        )
        table.get_by_role("link", name=row.link.display_label, exact=True).click()
        section = page.get_by_role("heading", name="CAPA evidence").locator(
            "xpath=ancestor::section[1]"
        )
        cell = section.get_by_role("cell").filter(has_text=reference)
        assert description in cell.inner_text()
        readings["External link", width] = section.locator(".vr-table-wrap").evaluate(
            "el => el.scrollWidth - el.clientWidth"
        )
    assert max(readings.values()) <= 1, readings


def test_action_person_who_adds_evidence_after_marking_done_is_not_told_read_only(page, plan, demo):
    finish(plan, the_action(plan))
    sign_in(page, "demo_technical", demo.password)
    open_plan(page, plan)
    notices = page.locator('main .alert[role="status"]').all_inner_texts()
    add = evidence_row(page).get_by_role("link", name="Add files to this action")
    add.focus()
    page.keyboard.press("Enter")
    dialog = dialog_of(page)
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    files = dialog.locator("input[type=file]")
    expect(files).to_be_focused()
    chosen = {
        "name": "final-handover.txt",
        "mimeType": "text/plain",
        "buffer": b"Synthetic manifest",
    }
    with page.expect_file_chooser() as chooser:
        page.keyboard.press("Enter")
    chooser.value.set_files(chosen)
    remove = dialog.get_by_role("button", name="Remove final-handover.txt")
    expect(remove).to_be_visible()
    page.keyboard.press("Tab")
    expect(remove).to_be_focused()
    page.keyboard.press("Tab")
    expect(field(dialog, "Description")).to_be_focused()
    page.keyboard.type("Final handover")
    page.keyboard.press("Tab")
    expect(dialog.get_by_role("combobox", name="Insert a saved reason")).to_be_focused()
    page.keyboard.press("Tab")
    expect(field(dialog, "Reason")).to_be_focused()
    page.keyboard.type("Keep the final handover with the action.")
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Shift+Tab")
    expect(field(dialog, "Description")).to_be_focused()
    page.keyboard.press("Enter")
    expect(dialog).to_be_hidden()
    assert CapaEvidenceFile.objects.get(action__capa=plan).description == "Final handover"
    assert not any(
        "Read only" in message and "evidence" not in message.lower() for message in notices
    ), notices


def test_keyboard_removes_only_the_chosen_file_from_an_evidence_batch(page, plan, demo):
    sign_in(page, "demo_technical", demo.password)
    open_plan(page, plan)
    add = evidence_row(page).get_by_role("link", name="Add files to this action")
    add.focus()
    page.keyboard.press("Enter")
    dialog = dialog_of(page)
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    files = dialog.locator("input[type=file]")
    expect(files).to_be_focused()
    with page.expect_file_chooser() as chooser:
        page.keyboard.press("Enter")
    names = ("day-count.txt", "night-count.txt")
    chooser.value.set_files(
        [{"name": name, "mimeType": "text/plain", "buffer": b"Inventory count."} for name in names]
    )
    first, second = [
        dialog.get_by_role("button", name=f"Remove {name}", exact=True) for name in names
    ]
    for button in (first, second):
        expect(button).to_be_visible()
        page.keyboard.press("Tab")
        expect(button).to_be_focused()
    page.keyboard.press("Enter")
    expect(second).to_have_count(0)
    expect(files).to_be_focused()
    page.keyboard.press("Tab")
    expect(first).to_be_focused()
    page.keyboard.press("Tab")
    expect(field(dialog, "Description")).to_be_focused()
    page.keyboard.type("Day count.")
    page.keyboard.press("Tab")
    expect(dialog.get_by_role("combobox", name="Insert a saved reason")).to_be_focused()
    page.keyboard.press("Tab")
    expect(field(dialog, "Reason")).to_be_focused()
    page.keyboard.type("Keep the dispatch count.")
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Shift+Tab")
    expect(field(dialog, "Description")).to_be_focused()
    page.keyboard.press("Enter")
    expect(dialog).to_be_hidden()
    assert list(
        CapaEvidenceFile.objects.filter(action__capa=plan).values_list("original_name", flat=True)
    ) == [names[0]]


def test_system_and_scheme_can_be_told_apart_when_their_names_contain_commas(page, plan, demo):
    action = the_action(plan)
    number = "ORD-234"
    sources = (
        ("north-dispatch", "Dispatch, North", "Packing"),
        ("dispatch", "Dispatch", "North, Packing"),
    )
    for slug, name, scheme in sources:
        system = create_system(actor=actor("admin"), key=slug, name=name, kind="other")
        add_order(plan, action, system, scheme, number, number)
    sign_in(page, "demo_supervisor", demo.password)
    finish(plan, action)
    page.goto(reverse("nonconformance:capa-action-verify", args=[plan.pk, action.pk]))
    rows = dialog_of(page).locator("dd li").filter(has_text=number)
    expect(rows).to_have_count(2)
    verification = rows.all_inner_texts()
    ready_to_close(plan, action)
    page.goto(reverse("nonconformance:capa-close", args=[plan.pk]))
    dialog = dialog_of(page)
    rows = dialog.locator("li li").filter(has_text=number)
    expect(rows).to_have_count(2)
    preview = rows.all_inner_texts()
    sign(dialog, "Read both source records.", demo.password)
    rows = panel_disclosure(overview(page), 1).locator("li li").filter(has_text=number)
    expect(rows).to_have_count(2)
    archive = rows.all_inner_texts()
    stored = signoffs.signed(SignOff.objects.get(pk=plan.closings.get().sign_off_id))["record"]
    held = stored["actions"][0]["evidence"]["records"]
    assert [(r["system"], r["scheme"]) for r in held] == [
        (name, scheme) for _, name, scheme in sources
    ]
    indistinguishable = {
        label: texts
        for label, texts in (
            ("Verify", verification),
            ("What you sign", preview),
            ("What was signed", archive),
        )
        if texts[0] == texts[1]
    }
    assert not indistinguishable, indistinguishable
