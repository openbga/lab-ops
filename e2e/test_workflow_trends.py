"""Trend rules and the CAPA decision of a trend, in the browser on the demonstration laboratory: a
supervisor writes a rule that is reached when it is saved, finds the trend waiting, opens a CAPA for
it from the form dialog and finds the trend on the CAPA's page; "No CAPA is needed" needs a reason
and is recorded once; a technical user reads the Trends, a trend and the rules with no write
controls; and the three pages fit a phone and a desktop in both themes."""

# Named to sort late: CI splits the files into jobs by their
# position in name order (see test_workflow_capa_effectiveness_check.py).

import re

import pytest
from conftest import NARROW, Lab
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

AREA = "Synthetic Bay Z"
RULE = "Synthetic bay rule"


def user(name):
    from accounts.models import User

    return User.objects.get(username=f"demo_{name}")


def raise_records(area=AREA, count=3):
    from nonconformance import services
    from nonconformance.models import Severity, Source

    return [
        services.raise_nonconformance(
            actor=user("supervisor"),
            title=f"Synthetic bay problem {index}",
            description="Synthetic.",
            source=Source.INTERNAL,
            severity=Severity.MINOR,
            area=area,
        )
        for index in range(count)
    ]


def reach_trend(rule=RULE):
    """A rule by area, three records in one area and the rule counted: one trend waiting."""
    from nonconformance import trends
    from nonconformance.models import Trend, TrendGrouping

    raise_records()
    trends.create_rule(
        actor=user("supervisor"),
        name=rule,
        sources=[],
        grouping=TrendGrouping.AREA,
        period_days=7,
        threshold=3,
    )
    return Trend.objects.get(rule_name=rule)


def form_of(page: Page, submit: str):
    """The form just opened by a link: the form dialog when the route is one, else the page. Visible
    is not ready: the dialog's form is inert until it has loaded."""
    expect(page.get_by_role("button", name=submit, exact=True)).to_be_visible()
    dialog = page.locator("#vr-form-dialog")
    if not dialog.is_visible():
        return page.locator("#main")
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    return dialog


def sideways(page: Page, where: str, problems: list):
    if page.viewport_size["width"] < 576:  # the phone checks also cover the 44px touch targets
        check(page, where, problems)
    elif page.evaluate("document.documentElement.scrollWidth > window.innerWidth"):
        problems.append(f"{where}: the page scrolls sideways")


def test_a_supervisor_writes_a_rule_and_opens_a_capa_for_its_trend(page: Page, demo: Lab):
    from nonconformance.models import Capa, Trend, TrendDecision, TrendRule

    raise_records()
    page.set_viewport_size(NARROW)
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/quality/trends/rules/")
    page.get_by_role("link", name="New rule", exact=True).first.click()
    dialog = form_of(page, "Save rule")

    # A name and a threshold outside its limits are refused and what was typed stays.
    field(dialog, "Name").fill(RULE)
    dialog.get_by_label("By area", exact=True).check()
    field(dialog, "Period in days").fill("7")
    field(dialog, "Threshold").fill("1")
    dialog.get_by_role("button", name="Save rule", exact=True).click()
    expect(dialog).to_contain_text("greater than or equal to 2")
    expect(field(dialog, "Name")).to_have_value(RULE)
    assert not TrendRule.objects.filter(name=RULE).exists()

    field(dialog, "Threshold").fill("3")
    dialog.get_by_role("button", name="Save rule", exact=True).click()
    expect(page.get_by_text("Trend rule saved.")).to_be_visible()
    expect(page.get_by_text("waits for a CAPA decision")).to_be_visible()
    expect(page).to_have_url(re.compile(r"/quality/trends/$"))
    row = page.locator("table tbody tr").filter(has_text=RULE)
    expect(row).to_contain_text(AREA)
    expect(row).to_contain_text("Waiting for a decision")
    row.get_by_role("link", name="TRD-").click()
    trend = Trend.objects.get(rule_name=RULE)
    expect(page.get_by_role("heading", level=1)).to_contain_text(trend.number)
    expect(page.get_by_text("Waiting for a decision").first).to_be_visible()
    expect(page.locator("#records-heading")).to_be_visible()

    page.get_by_role("link", name="Start a CAPA", exact=True).first.click()
    dialog = form_of(page, "Start a CAPA")
    expect(field(dialog, "Title")).to_have_value(f"{RULE}: {AREA}")
    expect(field(dialog, "Problem statement")).to_contain_text(trend.number)
    dialog.locator("[name=reason]").fill("The issue has occurred repeatedly.")
    dialog.get_by_role("button", name="Start a CAPA", exact=True).click()
    expect(page.get_by_text("CAPA opened for this trend.")).to_be_visible()
    capa = Capa.objects.get(title=f"{RULE}: {AREA}")
    expect(page).to_have_url(re.compile(rf"/capas/{capa.pk}/$"))
    panel = page.locator("section[aria-labelledby=trends-heading]")
    expect(panel).to_contain_text(trend.number)
    expect(panel).to_contain_text("CAPA opened")
    trend.refresh_from_db()
    assert (trend.decision, trend.capa_id) == (TrendDecision.CAPA_OPENED, capa.pk)

    # The trend now shows its decision and offers none.
    panel.get_by_role("link", name=trend.number).click()
    expect(page.locator("#decision-heading")).to_be_visible()
    expect(page.get_by_role("link", name="Start a CAPA", exact=True)).to_have_count(0)
    expect(page.get_by_role("link", name="Link a CAPA or record no CAPA")).to_have_count(0)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_no_capa_needs_a_reason_and_is_recorded_once(page: Page, demo: Lab):
    from nonconformance.models import TrendDecision

    trend = reach_trend()
    page.set_viewport_size(NARROW)
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/quality/trends/{trend.pk}/")
    page.get_by_role("link", name="Link a CAPA or record no CAPA").click()
    dialog = form_of(page, "Record decision")
    dialog.get_by_label("No CAPA is needed", exact=True).check()
    submit = dialog.get_by_role("button", name="Record decision", exact=True)
    submit.click()
    expect(dialog).to_contain_text("Say why no CAPA is needed.")
    expect(dialog.get_by_label("No CAPA is needed", exact=True)).to_be_checked()
    trend.refresh_from_db()
    assert trend.decision == ""

    field(dialog, "Reason").fill("Synthetic: each was corrected on its own.")
    submit.click()
    expect(page.get_by_text("CAPA decision recorded.")).to_be_visible()
    section = page.locator("section[aria-labelledby=decision-heading]")
    expect(section).to_contain_text("No CAPA")
    expect(section).to_contain_text("Synthetic: each was corrected on its own.")
    expect(page.get_by_role("link", name="Link a CAPA or record no CAPA")).to_have_count(0)
    expect(page.get_by_role("link", name="Start a CAPA", exact=True)).to_have_count(0)
    trend.refresh_from_db()
    assert trend.decision == TrendDecision.NO_CAPA
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_a_technical_user_reads_trends_and_rules_without_write_controls(page: Page, demo: Lab):
    trend = reach_trend()
    sign_in(page, "demo_technical", demo.password)
    page.goto("/quality/trends/")
    expect(page.get_by_role("link", name=trend.number)).to_be_visible()
    page.get_by_role("link", name="Trend rules", exact=True).click()
    expect(page.get_by_role("table").first).to_contain_text(RULE)
    expect(page.get_by_text("Supervisors write the trend rules.")).to_be_visible()
    for name in ("New rule", "Change", "Retire"):
        expect(page.get_by_role("link", name=name)).to_have_count(0)
    page.goto(f"/quality/trends/{trend.pk}/")
    expect(
        page.get_by_text("A supervisor decides whether this trend needs a CAPA.")
    ).to_be_visible()
    for name in ("Start a CAPA", "Link a CAPA or record no CAPA"):
        expect(page.get_by_role("link", name=name)).to_have_count(0)
    assert page.request.get(f"/quality/trends/{trend.pk}/decision/").status == 403
    assert page.request.get("/quality/trends/rules/new/").status == 403
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_trend_pages_fit_a_phone_and_a_desktop_in_both_themes(page: Page, demo: Lab, view):
    trend = reach_trend()
    problems = []
    sign_in(page, "demo_supervisor", demo.password)
    for where, url in (
        ("Trends", "/quality/trends/"),
        ("A trend", f"/quality/trends/{trend.pk}/"),
        ("Trend rules", "/quality/trends/rules/"),
    ):
        page.goto(url)
        expect(page.get_by_role("heading", level=1)).to_be_visible()
        sideways(page, f"{where} ({view.theme})", problems)
        wrappers = page.locator(".vr-table-wrap")
        for index in range(wrappers.count()):
            over = wrappers.nth(index).evaluate("el => el.scrollWidth - el.clientWidth")
            if over > 0 and not view.phone:
                problems.append(f"{where}: a table scrolls sideways by {over}px on a desktop")
    page.goto(f"/quality/trends/{trend.pk}/")
    for name in ("Start a CAPA", "Link a CAPA or record no CAPA"):
        control = page.get_by_role("link", name=name, exact=True)
        control.scroll_into_view_if_needed()
        expect(control).to_be_visible()
    page.goto("/quality/trends/rules/")
    for name in ("New rule", "Change", "Retire"):
        control = page.get_by_role("link", name=name).first
        control.scroll_into_view_if_needed()
        expect(control).to_be_visible()
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
    assert not problems, "\n".join(problems)


def test_ticket_rule_counts_complaints_and_opens_the_tickets(page: Page, demo: Lab, view):
    from helpers import pick

    from taxonomy.models import RequestCategory

    category = RequestCategory.objects.get(key="complaint")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/quality/trends/rules/")
    page.get_by_role("link", name="New ticket rule", exact=True).click()
    dialog = form_of(page, "Save rule")
    name = "Complaint tickets this month"
    field(dialog, "Name").fill(name)
    dialog.get_by_label("Complaints only", exact=True).check()
    pick(dialog.locator('select[name="categories"]'), str(category.pk))
    dialog.get_by_label("By category", exact=True).check()
    field(dialog, "Period in days").fill("30")
    field(dialog, "Threshold").fill("2")
    dialog.get_by_role("button", name="Save rule", exact=True).click()
    expect(page).to_have_url(re.compile(r"/quality/trends/$"))
    row = page.locator("table tbody tr").filter(has_text=name)
    expect(row).to_contain_text("3 in 30 days")
    row.get_by_role("link", name="TRD-").click()
    tickets = page.locator("section[aria-labelledby=records-heading]")
    expect(tickets).to_contain_text("Tickets counted")
    links = tickets.get_by_role("link", name="REQ-")
    expect(links).to_have_count(3)
    problems = []
    sideways(page, f"Ticket trend ({view.theme})", problems)
    assert not problems
    first = links.first.inner_text()
    links.first.click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(first)
