"""Browser checks on the third revision of CAPA action evidence."""

import hashlib
import re

import pytest
from django.urls import reverse
from helpers import sign_in
from playwright.sync_api import expect
from test_capa import dialog_of
from test_capa_evidence import add_record, evidence_row, open_plan, the_action
from test_capa_evidence import plan as plan
from test_documentation import help_article, open_help
from test_review_capa_evidence import actor, change, finish, ready_to_close
from test_review_capa_evidence_verify import add_order
from test_review_signed_closing import overview, panel_disclosure, sign
from test_signed_closing import ready_nc as ready_nc

from core import signoffs
from core.models import SignOff
from links.models import ExternalSystem
from links.services import create_system
from nonconformance import capa_services, services

pytestmark = pytest.mark.django_db(transaction=True)


def record_lines(node):
    return [line.strip() for line in node.inner_text().splitlines() if line.strip()]


def signed_records(record):
    data = signoffs.signed(SignOff.objects.get(pk=record.closings.get().sign_off_id))["record"]
    return data["records"] if "records" in data else data["actions"][0]["evidence"]["records"]


def nc_order(record, system, scheme, identifier, label):
    record.refresh_from_db()
    return services.link_record(
        reason="Include the record reviewed.",
        actor=actor("supervisor"),
        nc=record,
        expected_revision=record.revision,
        system=system,
        record_type="order",
        identifier_scheme=scheme,
        identifier=identifier,
        display_label=label,
        role="involved",
    )


def test_record_parts_are_distinct_lines_with_literal_text_even_when_a_label_wraps(
    page, plan, ready_nc, demo
):
    system = create_system(actor=actor("admin"), key="river", name="River, East & West")
    number = "PKG-267"
    label = "Rinse < 10 units,\nthen record A & B"
    scheme = "Delivery,\ninternal"
    action = the_action(plan)
    add_order(plan, action, system, scheme, number, label)
    nc_order(ready_nc, system, scheme, number, label)
    expected = [
        "Rinse < 10 units, then record A & B",
        "Order in River, East & West",
        "Scheme: Delivery, internal",
        f"Identifier: {number}",
    ]
    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    link = evidence_row(page).get_by_role("link", name=expected[0], exact=True)
    assert record_lines(link.locator(".."))[:4] == expected
    for route in ("capa-action-done", "capa-action-verify"):
        if route.endswith("verify"):
            finish(plan, action)
        page.goto(reverse("nonconformance:" + route, args=[plan.pk, action.pk]))
        item = dialog_of(page).locator("dd li").filter(has_text=number)
        assert record_lines(item) == expected
    ready_to_close(plan, action)
    for record, route in ((plan, "capa-close"), (ready_nc, "close")):
        page.goto(reverse("nonconformance:" + route, args=[record.pk]))
        form = dialog_of(page)
        before = record_lines(form.locator("li").filter(has_text=number).last)
        wanted = expected.copy()
        if route == "close":
            wanted[0] += " (involved)"
        assert before == wanted
        sign(form, "Reviewed the delivery record.", demo.password)
        archived = panel_disclosure(overview(page), 1).locator("li").filter(has_text=number).last
        assert record_lines(archived) == before
        [stored] = signed_records(record)
        assert (stored["label"], stored["scheme"], stored["identifier"]) == (label, scheme, number)


def test_identifiers_keep_significant_internal_spaces_when_reading_or_signing(
    page, plan, ready_nc, demo
):
    system = ExternalSystem.objects.get(key="lis")
    action = the_action(plan)
    identifiers = ("PKG A 267", "PKG A  267")
    label = "Delivery docket"
    for number in identifiers:
        add_order(plan, action, system, "", number, label)
        nc_order(ready_nc, system, "", number, label)

    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    entries = evidence_row(page).get_by_role("link", name=label, exact=True)
    expect(entries).to_have_count(2)
    displayed = {"Evidence panel": [record_lines(entries.nth(i).locator("..")) for i in range(2)]}
    for route in ("capa-action-done", "capa-action-verify"):
        if route.endswith("verify"):
            finish(plan, action)
        page.goto(reverse("nonconformance:" + route, args=[plan.pk, action.pk]))
        rows = dialog_of(page).locator("dd li").filter(has_text=label)
        displayed[route] = [record_lines(row) for row in rows.all()]

    ready_to_close(plan, action)
    for record, route in ((plan, "capa-close"), (ready_nc, "close")):
        page.goto(reverse("nonconformance:" + route, args=[record.pk]))
        form = dialog_of(page)
        rows = form.locator("li:not(:has(li))").filter(has_text=label)
        displayed[route] = [record_lines(row) for row in rows.all()]
        sign(form, "Reviewed both incoming records.", demo.password)
        archived = (
            panel_disclosure(overview(page), 1).locator("li:not(:has(li))").filter(has_text=label)
        )
        displayed[route + " archive"] = [record_lines(row) for row in archived.all()]
        assert [row["identifier"] for row in signed_records(record)] == list(identifiers)

    wanted = [f"Identifier: {number}" for number in identifiers]
    seen = {
        surface: [line for row in rows for line in row if line.startswith("Identifier: ")]
        for surface, rows in displayed.items()
    }
    assert all(lines == wanted for lines in seen.values()), seen


def test_notice_tracks_an_action_person_from_open_to_done_to_verified(page, plan, demo):
    action = the_action(plan)
    sign_in(page, "demo_technical", demo.password)
    for state in ("open", "done", "verified"):
        if state == "done":
            finish(plan, action)
        elif state == "verified":
            change(
                capa_services.verify_action,
                plan,
                note="The evidence confirms completion.",
                action=action,
                result="verified",
            )
        open_plan(page, plan)
        notice = page.get_by_role("status").filter(has_text="Its owner or a supervisor works")
        text = notice.inner_text()
        assert ("mark done" in text) == (state == "open")
        assert ("add evidence" in text) == (state in ("open", "done"))
        evidence = evidence_row(page)
        expect(evidence.get_by_role("link", name="Add files to this action")).to_have_count(
            0 if state == "verified" else 1
        )


def card_overflow(table):
    return table.locator("..").evaluate("el => el.scrollWidth - el.clientWidth")


def test_removed_action_and_done_when_remain_readable_in_the_plan_and_evidence_cards(
    page, plan, demo, view
):
    row = add_record(plan)
    action = the_action(plan)
    description = "Read the manifest.\n" + "DispatchReference" * 15
    criterion = "All entries match " + "HandoverReference" * 14
    change(
        capa_services.update_action,
        plan,
        action=action,
        kind=action.kind,
        description=description,
        done_when=criterion,
        owner=action.owner,
        due_on=action.due_on,
        reason="Identify both references.",
    )
    change(capa_services.remove_action, plan, action=action, reason="Superseded requirement.")
    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    for heading in ("plan", "evidence"):
        table = page.locator(f"table[aria-labelledby={heading}-heading]")
        item = table.get_by_role("rowheader")
        assert description in item.inner_text()
        assert item.locator("s").inner_text() == description
        if heading == "plan":
            expect(item).to_contain_text(criterion)
        assert card_overflow(table) <= 1, (heading, view)
    row_link = page.get_by_role("link", name=row.link.display_label, exact=True)
    row_link.click()
    panel = page.get_by_role("heading", name="CAPA evidence").locator("xpath=ancestor::section[1]")
    assert description in panel.get_by_role("cell").first.inner_text()
    assert card_overflow(panel.get_by_role("table")) <= 1


def test_help_matches_the_identifier_line_for_a_label_equal_to_the_number_without_a_scheme(
    page, plan, ready_nc, demo
):
    system = ExternalSystem.objects.get(key="lis")
    number = "ORD-311"
    add_order(plan, the_action(plan), system, "", number, number)
    nc_order(ready_nc, system, "", number, number)
    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    name = evidence_row(page).get_by_role("link", name=number, exact=True)
    assert f"Identifier: {number}" in record_lines(name.locator(".."))
    open_help(page)
    article = help_article(page)
    expect(article).to_have_attribute("data-vr-documentation-id", "nonconformance-capa-detail")
    capa_help = (
        article.locator("dt", has_text=re.compile(r"^Linked records$"))
        .locator("+ dd")
        .text_content()
    )
    page.get_by_role("button", name="Close documentation", exact=True).click()
    page.goto(reverse("nonconformance:close", args=[ready_nc.pk]))
    form = dialog_of(page)
    assert f"Identifier: {number}" in record_lines(form.locator("li").filter(has_text=number).last)
    form.locator("[data-vr-documentation-toggle]").click()
    expect(article).to_have_attribute("data-vr-documentation-id", "nonconformance-close")
    nc_help = (
        article.locator("dt", has_text=re.compile(r"^Linked records$"))
        .locator("+ dd")
        .text_content()
    )
    contradicted = {
        surface: help_text
        for surface, help_text in (("CAPA detail", capa_help), ("Nonconformance closing", nc_help))
        if "identifier when it differs or has a scheme" in help_text
    }
    assert not contradicted, contradicted


def test_plan_card_fits_after_returning_an_action_with_an_evidence_reference(page, plan, demo):
    action = the_action(plan)
    add_record(plan)
    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    table = page.locator("table[aria-labelledby=plan-heading]")
    assert card_overflow(table) <= 1
    finish(plan, action)
    checksum = hashlib.sha512(b"Synthetic packing manifest").hexdigest()
    reason = f"The packing manifest with this checksum is missing from the evidence: {checksum}"
    change(capa_services.verify_action, plan, action=action, result="not_verified", note=reason)
    open_plan(page, plan)
    header = table.get_by_role("rowheader")
    expect(header).to_contain_text(reason)
    widths = {}
    for width in (1280, 1366, 1440):
        page.set_viewport_size({"width": width, "height": 860})
        widths[width] = card_overflow(table)
    assert max(widths.values()) <= 1, widths
