"""Confirmation of the two CAPA evidence interface changes in round five."""

import re

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from test_capa import dialog_of
from test_capa_evidence import evidence_row, open_plan, the_action
from test_capa_evidence import plan as plan
from test_documentation import help_article, open_help
from test_review_capa_evidence import change
from test_review_capa_evidence_confirm import card_overflow
from test_review_capa_evidence_final import approve, ask, update_action
from test_review_capa_evidence_verify import add_order

from links.models import ExternalSystem
from nonconformance import capa_services
from nonconformance.models import CapaEvidenceLink

pytestmark = pytest.mark.django_db(transaction=True)


def text_rects(element, text):
    return element.evaluate(
        """(el, text) => {
            const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            while (walker.nextNode()) {
                const node = walker.currentNode;
                const start = node.textContent.indexOf(text);
                if (start < 0) continue;
                const range = new Range();
                range.setStart(node, start);
                range.setEnd(node, start + text.length);
                return [...range.getClientRects()].map(r => [r.left, r.top, r.right, r.bottom]);
            }
            return [];
        }""",
        text,
    )


def identifier_fact(root):
    return root.locator("dt", has_text=re.compile(r"^Identifier$")).locator("+ dd")


def assert_identifier(root, number, scheme, width):
    fact = identifier_fact(root)
    # The dialog draws its form again after a refused save: wait until it shows the number.
    expect(fact).to_contain_text(scheme)
    for _ in range(50):
        rects = text_rects(fact, number)
        if rects:
            break
        root.page.wait_for_timeout(100)
    rendered = fact.inner_text()
    assert number in rendered and scheme in rendered
    assert rects and all(-1 <= left < right <= width + 1 for left, _, right, _ in rects)
    if width <= 390 and len(number) > 150:
        assert len(rects) > 1


def test_remove_shows_the_long_identifier_and_its_scheme_after_a_field_error(
    page, plan, demo, view
):
    system = ExternalSystem.objects.get(key="lis")
    action = the_action(plan)
    prefix = "IncomingManifest" * 10
    numbers = (prefix + "  B   72", prefix + "   B   72")
    scheme = "Dock & Dispatch"
    for number in numbers:
        add_order(plan, action, system, scheme, number, "Transfer receipt")
    sign_in(page, "demo_supervisor", demo.password)
    open_plan(page, plan)
    listed = evidence_row(page).get_by_role("link", name="Transfer receipt", exact=True)
    entry = listed.nth(1).locator("..")
    assert "Identifier: " + numbers[1] in entry.inner_text()
    entry.get_by_role("link", name=re.compile("^Remove")).click()
    form = dialog_of(page)
    assert_identifier(form, numbers[1], scheme, view.viewport["width"])
    form.get_by_role("button", name="Remove record", exact=True).click()
    expect(form).to_contain_text("required")
    assert_identifier(form, numbers[1], scheme, view.viewport["width"])
    field(form, "Reason").fill("The dispatch receipt belongs on another action.")
    form.get_by_role("button", name="Remove record", exact=True).click()
    expect(form).to_be_hidden()
    assert (
        CapaEvidenceLink.objects.get(action=action, removed_at__isnull=True).link.identifier
        == numbers[0]
    )


def test_remove_full_page_keeps_the_number_separate_from_optional_scheme_without_script(
    browser, live_server, plan, demo
):
    system = ExternalSystem.objects.get(key="lis")
    action = the_action(plan)
    pairs = (("RET 41", "Dock"), ("RET", "41 Dock"))
    for number, scheme in pairs:
        add_order(plan, action, system, scheme, number, "Return manifest")
    phone = {"width": 390, "height": 844}
    context = browser.new_context(
        base_url=live_server.url, java_script_enabled=False, viewport=phone
    )
    try:
        page = context.new_page()
        sign_in(page, "demo_supervisor", demo.password)
        for number, scheme in pairs:
            attached = CapaEvidenceLink.objects.get(action=action, link__identifier=number)
            page.goto(reverse("nonconformance:capa-evidence-unlink", args=[plan.pk, attached.pk]))
            expect(
                page.get_by_role("heading", name="Remove linked record", exact=True)
            ).to_be_visible()
            fact = identifier_fact(page.locator("main"))
            assert_identifier(page.locator("main"), number, scheme, phone["width"])
            part = fact.get_by_text(number, exact=True)
            part_scheme = fact.get_by_text(scheme, exact=True)
            expect(part).to_be_visible()
            expect(part_scheme).to_be_visible()
            # Read the browser's accessibility tree instead of inferring its output from the
            # concatenated text of the definition. The terms are separate static text nodes.
            session = context.new_cdp_session(page)
            definition = session.send(
                "Runtime.evaluate",
                {
                    "expression": "[...document.querySelectorAll('main dt')].find("
                    "el => el.textContent === 'Identifier').nextElementSibling"
                },
            )["result"]["objectId"]
            nearby = session.send("Accessibility.getPartialAXTree", {"objectId": definition})[
                "nodes"
            ]
            session.detach()
            children = next(
                node["childIds"] for node in nearby if node["role"]["value"] == "definition"
            )
            chunks = {
                node["name"]["value"].strip()
                for node in nearby
                if node["nodeId"] in children and node["role"]["value"] == "StaticText"
            }
            assert {number, scheme} <= chunks, nearby
    finally:
        context.close()


def test_more_time_shows_the_complete_multiline_action_before_and_after_a_decision(
    page, plan, demo, view
):
    action = the_action(plan)
    reference = "DispatchReference" * 9
    first = f"Reconcile the original manifest for {reference}."
    instructions = ("Dock A: use the < 8 count.", "Seal & log.")
    description = "\n".join([first, *instructions])
    update_action(plan, action, description)
    approve(plan)
    extension = ask(plan, action, "Waiting for both counts.")
    sign_in(page, "demo_supervisor", demo.password)
    for decided in (False, True):
        if decided:
            change(
                capa_services.decide_extension,
                plan,
                extension=extension,
                decision="refused",
                note="Both counts recorded.",
            )
        open_plan(page, plan)
        table = page.locator("table[aria-labelledby=extensions-heading]")
        header = table.get_by_role("rowheader")
        assert description in header.inner_text()
        expect(header).to_contain_text("Demo Technical staff")
        expect(table).to_contain_text("Refused" if decided else "Waiting for a decision")
        assert card_overflow(table) <= 1, view
        for text in (reference, *instructions):
            rects = text_rects(header, text)
            assert rects and all(
                -1 <= left < right <= view.viewport["width"] + 1 for left, _, right, _ in rects
            ), (view, text, rects)
        last_line = text_rects(header, instructions[-1])[-1]
        person = text_rects(header, "Demo Technical staff")[0]
        assert person[1] >= last_line[3] - 1, (view, last_line, person)
    open_help(page)
    guide = help_article(page)
    expect(guide).to_have_attribute("data-vr-documentation-id", "nonconformance-capa-detail")
    section = guide.locator("details").filter(
        has=page.locator("summary").filter(has_text="More time")
    )
    reference_text = (
        section.locator("dt", has_text=re.compile(r"^Action$")).locator("+ dd").text_content()
    )
    assert "in full, with its person below" in reference_text
