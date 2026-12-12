"""Round-four browser checks for evidence identifiers and CAPA action tables."""

import hashlib
import re
from datetime import timedelta

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from test_capa import dialog_of
from test_capa_evidence import evidence_row, open_plan, the_action
from test_capa_evidence import plan as plan
from test_documentation import help_article, open_help
from test_review_capa_evidence import actor, change, finish, ready_to_close
from test_review_capa_evidence_confirm import card_overflow, nc_order, record_lines, signed_records
from test_review_capa_evidence_verify import add_order
from test_review_signed_closing import overview, panel_disclosure, sign
from test_signed_closing import ready_nc as ready_nc

from links.models import ExternalSystem
from links.services import update_link
from nonconformance import capa_services
from nonconformance.models import CapaEvidenceLink

pytestmark = pytest.mark.django_db(transaction=True)


def check_identifier_rows(rows, identifiers, width):
    """Read the painted text and measure its line fragments against the viewport."""
    assert len(rows) == len(identifiers)
    for row, identifier in zip(rows, identifiers, strict=True):
        assert "Identifier: " + identifier in record_lines(row)
        fragments = row.evaluate(
            """(el, wanted) => {
                const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
                while (walker.nextNode()) {
                    const node = walker.currentNode;
                    const start = node.textContent.indexOf(wanted);
                    if (start < 0) continue;
                    const range = new Range();
                    range.setStart(node, start);
                    range.setEnd(node, start + wanted.length);
                    return Array.from(range.getClientRects(), r => [r.left, r.right]);
                }
                return [];
            }""",
            identifier,
        )
        assert fragments and all(-1 <= left < right <= width + 1 for left, right in fragments)
        if width <= 390 and len(identifier) > 150:
            assert len(fragments) >= 2


def help_item(article, label):
    return (
        article.locator("dt", has_text=re.compile("^" + re.escape(label) + "$"))
        .locator("+ dd")
        .text_content()
    )


def test_long_identifiers_wrap_with_their_spaces_and_stay_as_signed_after_a_correction(
    page, plan, ready_nc, demo, view
):
    action = the_action(plan)
    system = ExternalSystem.objects.get(key="lis")
    manifest = "ManifestReference" * 9
    originals = (f"PKG   {manifest}  Day", f"PKG    {manifest}  Day")
    label = "Day shift receipt"
    links = []
    for identifier in originals:
        add_order(plan, action, system, "Receiving", identifier, label)
        links.append(nc_order(ready_nc, system, "Receiving", identifier, label).link)
    width = view.viewport["width"]
    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    entries = evidence_row(page).get_by_role("link", name=label, exact=True).all()
    check_identifier_rows([entry.locator("..") for entry in entries], originals, width)
    open_help(page)
    article = help_article(page)
    expect(article).to_have_attribute("data-vr-documentation-id", "nonconformance-capa-detail")
    assert "spaces kept exactly as stored" in help_item(article, "Linked records")
    page.get_by_role("button", name="Close documentation").click()

    for route in ("evidence-add", "evidence-link", "action-done", "action-verify"):
        if route == "action-verify":
            finish(plan, action)
        page.goto(reverse("nonconformance:capa-" + route, args=[plan.pk, action.pk]))
        rows = dialog_of(page).locator("dd li").filter(has_text=label).all()
        check_identifier_rows(rows, originals, width)

    ready_to_close(plan, action)
    for record, route in ((plan, "capa-close"), (ready_nc, "close")):
        page.goto(reverse("nonconformance:" + route, args=[record.pk]))
        form = dialog_of(page)
        rows = form.locator("li:not(:has(li))").filter(has_text=label).all()
        check_identifier_rows(rows, originals, width)
        if route == "close":
            form.locator("[data-vr-documentation-toggle]").click()
            expect(article).to_have_attribute("data-vr-documentation-id", "nonconformance-close")
            assert "spaces kept exactly as stored" in help_item(article, "Linked records")
            page.get_by_role("button", name="Close documentation").click()
        sign(form, "Compared both receipts.", demo.password)
        expect(page.get_by_text(re.compile(r"closed and signed\.", re.I))).to_be_visible()

    for link in links:
        update_link(
            actor=actor("supervisor"),
            link_id=link.pk,
            expected_revision=link.revision,
            display_label="Corrected receipt",
            reason="Correct the display label.",
        )
    open_plan(page, plan)
    expect(evidence_row(page).get_by_role("link", name="Corrected receipt")).to_have_count(2)
    for record, route in ((plan, "capa-detail"), (ready_nc, "detail")):
        page.goto(reverse("nonconformance:" + route, args=[record.pk]))
        archive = panel_disclosure(overview(page), 1)
        rows = archive.locator("li:not(:has(li))").filter(has_text=label).all()
        check_identifier_rows(rows, originals, width)
        expect(archive).not_to_contain_text("Corrected receipt")
        assert [(row["label"], row["identifier"]) for row in signed_records(record)] == [
            (label, number) for number in originals
        ]


def test_removal_form_identifies_the_record_chosen_from_the_evidence_panel(page, plan, demo):
    action = the_action(plan)
    system = ExternalSystem.objects.get(key="lis")
    identifiers = ("ORD A  69", "ORD A   69")
    label = "Evening manifest"
    for number in identifiers:
        add_order(plan, action, system, "", number, label)
    sign_in(page, "demo_supervisor", demo.password)
    confirmations = []
    for index, number in enumerate(identifiers):
        open_plan(page, plan)
        links = evidence_row(page).get_by_role("link", name=label, exact=True)
        entry = links.nth(index).locator("..")
        assert "Identifier: " + number in record_lines(entry)
        entry.get_by_role("link", name=re.compile(r"^Remove")).click()
        form = dialog_of(page)
        expect(form.get_by_role("heading", name="Remove linked record")).to_be_visible()
        confirmations.append(
            form.locator("dt", has_text=re.compile(r"^Identifier$")).locator("+ dd").inner_text()
        )
        if index == 0:
            form.get_by_role("link", name="Cancel", exact=True).click()
        else:
            field(form, "Reason").fill("Wrong manifest.")
            form.get_by_role("button", name="Remove record", exact=True).click()
            expect(form).to_be_hidden()
    remaining = CapaEvidenceLink.objects.get(action=action, removed_at__isnull=True)
    assert remaining.link.identifier == identifiers[0]
    assert confirmations == list(identifiers)


def update_action(plan, action, text):
    change(
        capa_services.update_action,
        plan,
        action=action,
        kind=action.kind,
        description=text,
        owner=action.owner,
        due_on=action.due_on,
        done_when=action.done_when,
        reason="Specify the collection.",
    )


def approve(plan):
    change(capa_services.submit_plan, plan, note="The proposed plan is ready for review.")
    change(capa_services.approve_plan, plan, reason="The proposed actions address the cause.")


def ask(plan, action, reason):
    return change(
        capa_services.ask_extension,
        plan,
        role="technical",
        action=action,
        new_due_on=action.due_on + timedelta(days=4),
        reason=reason,
    )


def test_plan_and_more_time_hold_long_request_decision_finish_and_verification_notes(
    page, plan, demo, view
):
    action = the_action(plan)
    lookup = hashlib.sha512(b"Synthetic courier check").hexdigest()
    description = "Review" + lookup
    update_action(plan, action, description)
    approve(plan)
    reason, decision = (text + lookup for text in ("Awaiting manifest ", "Filed manifest "))
    extension = ask(plan, action, reason)
    change(
        capa_services.decide_extension, plan, extension=extension, decision="granted", note=decision
    )
    notes = ("Reconciled reference " + lookup, "Verified reference " + lookup)
    change(capa_services.finish_action, plan, role="technical", action=action, note=notes[0])
    change(capa_services.verify_action, plan, action=action, result="verified", note=notes[1])

    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    requests = page.locator("table[aria-labelledby=extensions-heading]")
    plan_table = page.locator("table[aria-labelledby=plan-heading]")
    for width in [view.viewport["width"]] if view.phone else [1280, 1366, 1440]:
        page.set_viewport_size({**view.viewport, "width": width})
        expect(requests.get_by_role("rowheader")).to_contain_text(description[:115])
        for expected in (reason, decision):
            expect(requests).to_contain_text(expected)
        for expected in (description, *notes):
            expect(plan_table).to_contain_text(expected)
        assert card_overflow(requests) <= 1, ("More time", width)
        assert card_overflow(plan_table) <= 1, ("Plan", width)


def test_supervisor_can_tell_two_pending_extension_actions_apart_from_their_rows(page, plan, demo):
    action = the_action(plan)
    prefix = (
        "Reconcile the manifest against each dispatch ledger and document all unresolved "
        "differences for supervisor review before releasing the "
    )
    descriptions = (prefix + "morning collection.", prefix + "evening collection.")
    update_action(plan, action, descriptions[0])
    other = change(
        capa_services.add_action,
        plan,
        reason="Address the cause found in the review.",
        kind=action.kind,
        description=descriptions[1],
        owner=action.owner,
        due_on=action.due_on,
        done_when=action.done_when,
    )
    approve(plan)
    pending = [ask(plan, assigned, "Awaiting ledger confirmation.") for assigned in (action, other)]
    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    rows = page.locator("table[aria-labelledby=extensions-heading]").get_by_role("rowheader")
    expect(rows).to_have_count(2)
    representations = [
        (
            row.inner_text(),
            row.aria_snapshot(),
            row.evaluate("el => [el, ...el.querySelectorAll('[title]')].map(item => item.title)"),
        )
        for row in rows.all()
    ]
    for request, description in zip(pending, descriptions, strict=True):
        path = reverse("nonconformance:capa-extension-decide", args=[plan.pk, request.pk])
        page.locator("table[aria-labelledby=extensions-heading]").get_by_role(
            "link", name="Decide", exact=True
        ).and_(page.locator(f"a[href='{path}']")).click()
        form = dialog_of(page)
        expect(form.get_by_role("heading", name="Decide on more time")).to_be_visible()
        expect(form.locator("dt", has_text=re.compile(r"^Action$")).locator("+ dd")).to_have_text(
            description
        )
        form.get_by_role("link", name="Cancel", exact=True).click()
        expect(form).to_be_hidden()

    for description in descriptions:
        assert any(
            description in snapshot and (description in visible or description in titles)
            for visible, snapshot, titles in representations
        ), representations
