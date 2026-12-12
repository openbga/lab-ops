"""The Due column in the courier CAPA's Plan table."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import sign_in
from playwright.sync_api import expect
from test_documentation import help_article, open_help
from test_review_capa_evidence import actor, change
from test_review_capa_evidence_confirm import card_overflow
from test_review_capa_evidence_final import approve, help_item

from nonconformance import capa_services, capa_views
from nonconformance.models import Capa

pytestmark = pytest.mark.django_db(transaction=True)

COURIER = "Courier pickup changes reach the laboratory"


def add_check(capa, description, due_on):
    return change(
        capa_services.add_action,
        capa,
        reason="Address the cause found in the review.",
        kind="corrective",
        description=description,
        owner=actor("technical"),
        due_on=due_on,
        done_when="The shift lead records the check.",
    )


def request_date(capa, action, new_due_on):
    return change(
        capa_services.ask_extension,
        capa,
        action=action,
        role=action.owner.username.removeprefix("demo_"),
        new_due_on=new_due_on,
        reason="Allow time for the courier to confirm.",
    )


def mixed_rows(capa):
    extended = capa.actions.get(extensions__state="granted")
    waiting = capa.actions.get(extensions__state="asked")
    verified = capa.actions.get(state="verified")
    first_due = extended.extensions.get(state="granted").due_on_before
    waiting_date = waiting.extensions.get(state="asked").new_due_on

    new_due = max(timezone.localdate(), extended.due_on, waiting.due_on) + timedelta(days=2)
    granted = request_date(capa, extended, new_due)
    change(
        capa_services.decide_extension,
        capa,
        note="Allow time to complete the action.",
        extension=granted,
        decision="granted",
    )
    next_date = new_due + timedelta(days=7)
    request_date(capa, extended, next_date)

    # Display the plan as it will read two days after the second granted extension.
    today = new_due + timedelta(days=2)
    due_today = add_check(capa, "Confirm the departure board.", today)
    boundary = add_check(capa, "Check the next monthly timetable.", today + timedelta(days=30))
    done = add_check(capa, "File the route acknowledgement.", new_due)
    approve(capa)
    change(capa_services.finish_action, capa, action=done, role="technical", note="Receipt filed.")

    return today, [
        (
            extended,
            [
                str(new_due),
                "Overdue 2 d",
                "Extended 2 times,",
                f"first due {first_due}",
                "More time asked",
                f"to {next_date}",
            ],
        ),
        (
            waiting,
            [
                str(waiting.due_on),
                f"Overdue {(today - waiting.due_on).days} d",
                "More time asked",
                f"to {waiting_date}",
            ],
        ),
        (due_today, [str(due_today.due_on), "Due today"]),
        (boundary, [str(boundary.due_on), "Due in 30 d"]),
        (done, [str(done.due_on)]),
        (verified, [str(verified.due_on)]),
    ]


def due_cell(table, action):
    return (
        table.locator("tbody tr")
        .filter(has=table.page.get_by_role("rowheader").filter(has_text=action.description))
        .locator('td[data-vr-label="Due"]')
    )


def test_courier_plan_fits_and_due_lines_remain_readable(page, demo, view):
    capa = Capa.objects.get(title=COURIER)
    sign_in(page, "demo_supervisor", demo.password)
    url = reverse("nonconformance:capa-detail", args=[capa.pk])
    page.goto(url)
    table = page.locator("table[aria-labelledby=plan-heading]")
    expect(table).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    widths = [390] if view.phone else [1280, 1366, 1440]

    # Check the exact seeded record that exhibited the original desktop overflow.
    for width in widths:
        page.set_viewport_size({**view.viewport, "width": width})
        assert card_overflow(table) == 0, ("seeded courier plan", width, view.theme)

    today, rows = mixed_rows(capa)
    with patch.object(capa_views, "timezone", wraps=timezone) as lab_clock:
        lab_clock.localdate.return_value = today
        page.goto(url)
    expect(table.locator("tbody tr")).to_have_count(len(rows))
    for width in widths:
        page.set_viewport_size({**view.viewport, "width": width})
        assert card_overflow(table) == 0, ("mixed courier plan", width, view.theme)
        for action, expected_lines in rows:
            cell = due_cell(table, action)
            value = cell.locator("div").first
            lines = [line.strip() for line in value.inner_text().splitlines() if line.strip()]
            assert lines == expected_lines, (width, view.theme, action.description, lines)
            assert value.evaluate(
                """el => {
                    const cell = el.closest('td').getBoundingClientRect();
                    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
                    while (walker.nextNode()) {
                        if (!walker.currentNode.textContent.trim()) continue;
                        const range = new Range();
                        range.selectNodeContents(walker.currentNode);
                        for (const rect of range.getClientRects()) {
                            if (rect.width <= 0 || rect.left < Math.max(0, cell.left) - 1 ||
                                rect.right > Math.min(innerWidth, cell.right) + 1 ||
                                rect.top < cell.top - 1 || rect.bottom > cell.bottom + 1) {
                                return false;
                            }
                        }
                    }
                    return true;
                }"""
            ), (width, view.theme, action.description)
            if view.phone:
                expect(cell).to_have_attribute("data-vr-label", "Due")
                assert cell.evaluate("el => getComputedStyle(el, '::before').content") == '"Due"'


def test_due_help_matches_an_open_action_beyond_the_warning_window(page, demo):
    capa = Capa.objects.get(title=COURIER)
    due_on = timezone.localdate() + timedelta(days=31)
    future = add_check(capa, "Review the courier's next timetable.", due_on)
    approve(capa)
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("nonconformance:capa-detail", args=[capa.pk]))
    table = page.locator("table[aria-labelledby=plan-heading]")
    actual = due_cell(table, future).inner_text().strip()
    assert str(due_on) in actual
    open_help(page)
    guide = help_article(page)
    expect(guide).to_have_attribute("data-vr-documentation-id", "nonconformance-capa-detail")
    due_help = help_item(guide, "Due")
    for term in ("Overdue", "Due today", "30 days", "Extended", "first due", "More time asked"):
        assert term in due_help
    if "or Scheduled" in due_help:
        assert "Scheduled" in actual, (due_help, actual)
