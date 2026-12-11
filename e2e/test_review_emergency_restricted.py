"""Review the opening form and its corresponding access records on phone and desktop."""

import re

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from test_emergency_restricted import (
    AGENT,
    REVIEWER,
    ended_use,
    no_sideways_scroll,
    restricted_ticket,
)

pytestmark = pytest.mark.django_db(transaction=True)


def test_who_opened_it_shows_the_reviewed_use_below_the_capacity(page, demo, view):
    ticket = restricted_ticket()
    use = ended_use(ticket)
    sign_in(page, REVIEWER, demo.password)

    page.goto(reverse("access_review:emergency"))
    listed = page.get_by_role("row").filter(has=page.get_by_role("link", name=use.number))
    expect(listed.get_by_text(ticket.number, exact=True)).to_be_visible()
    expect(listed.get_by_text("Opening the restricted ticket", exact=True)).to_be_visible()
    expect(listed.get_by_text("Waiting for review", exact=True)).to_be_visible()
    no_sideways_scroll(page)

    listed.get_by_role("link", name=use.number).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(use.number)
    expect(page.get_by_role("heading", name="Opened during the use")).to_be_visible()
    expect(page.get_by_text("Opened the ticket", exact=True)).to_be_visible()
    expect(page.get_by_text(use.explanation, exact=True)).to_be_visible()
    no_sideways_scroll(page)

    page.get_by_role("link", name=ticket.number, exact=True).click()
    page.get_by_role("button", name="More", exact=True).click()
    page.get_by_role("link", name="Who opened it", exact=True).click()
    table = page.get_by_role("table", name="Access records")
    marked = table.get_by_role("row").filter(has_text=use.number)
    expect(marked).to_have_count(1)
    expect(marked.get_by_text(AGENT, exact=True)).to_be_visible()
    expect(marked.get_by_text("Opened the ticket", exact=True)).to_be_visible()
    capacity = marked.get_by_role("cell", name=re.compile("Laboratory staff"))
    expect(capacity.get_by_text(use.number, exact=True)).to_be_visible()
    capacity.get_by_text(use.number, exact=True).scroll_into_view_if_needed()
    expect(capacity.get_by_text(use.number, exact=True)).to_be_in_viewport(ratio=1)
    ordinary = table.get_by_role("row").filter(has_text=REVIEWER)
    expect(ordinary).to_have_count(1)
    expect(ordinary.get_by_text("Laboratory staff", exact=True)).to_be_visible()
    no_sideways_scroll(page)
    assert page.console_errors == []

    # The Capacity help places the emergency use below the staff capacity. Measure the actual
    # lines, including any wrapping of the word Laboratory on a phone.
    label_bottom, use_top = capacity.evaluate(
        """cell => {
            function boundsOf(phrase) {
                const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
                while (walker.nextNode()) {
                    const text = walker.currentNode;
                    const start = text.textContent.indexOf(phrase);
                    if (start < 0) continue;
                    const range = new Range();
                    range.setStart(text, start);
                    range.setEnd(text, start + phrase.length);
                    return range.getBoundingClientRect();
                }
                throw new Error("Missing text in Capacity cell: " + phrase);
            }
            return [boundsOf("Laboratory staff").bottom, boundsOf("Emergency access").top];
        }"""
    )
    assert use_top >= label_bottom - 1, (label_bottom, use_top)


@pytest.mark.confirmation
def test_full_page_without_script_keeps_the_reason_after_a_validation_error(
    browser, demo, live_server, view
):
    from desk.models import EmergencyAccess

    ticket = restricted_ticket()
    before = EmergencyAccess.objects.count()
    with browser.new_context(
        base_url=live_server.url,
        java_script_enabled=False,
        viewport=view.viewport,
        color_scheme=view.theme,
    ) as session:
        tab = session.new_page()
        sign_in(tab, AGENT, demo.password)
        tab.goto(reverse("desk:request-emergency-open", args=[ticket.pk]))
        expect(tab.get_by_role("heading", level=1)).to_contain_text(ticket.number)
        expect(tab.get_by_text(f"members of its team, {ticket.team.name},")).to_be_visible()
        expect(tab.get_by_text(ticket.subject, exact=True)).to_have_count(0)
        reason = tab.get_by_label("Reporting a critical or urgent result")
        reason.check()
        field(tab, "Your password").fill(demo.password)
        tab.get_by_role("button", name="Open with emergency access").click()
        expect(
            tab.get_by_text("Say why you need it, without patient information.").first
        ).to_be_visible()
        expect(reason).to_be_checked()
        expect(field(tab, "Your password")).to_have_count(0)
        assert EmergencyAccess.objects.count() == before
        no_sideways_scroll(tab)


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.xfail(
    strict=True,
    reason="Predates this change: the Emergency access tab keeps its inline status form, which "
    "works without script; the shared Filter and sort sheet needs script on a phone (round 1 L3, "
    "verification M1). Kept as a known limit.",
)
def test_phone_status_filter_opens_from_the_filter_and_sort_sheet(page, demo, theme):
    page.set_viewport_size({"width": 390, "height": 844})
    page.emulate_media(color_scheme=theme)
    use = ended_use(restricted_ticket())
    sign_in(page, REVIEWER, demo.password)
    page.goto(reverse("access_review:emergency"))
    expect(page.get_by_role("link", name=use.number)).to_be_visible()
    toggle = page.get_by_role("button", name=re.compile(r"^Filter and sort"))
    expect(toggle).to_be_visible()
    toggle.click()
    sheet = page.get_by_role("dialog", name="Filter and sort")
    expect(sheet).to_be_visible()
    expect(field(sheet, "Status")).to_be_visible()
