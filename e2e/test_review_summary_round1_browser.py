"""Round 1 browser regressions for the audit summary, its navigation and operator help."""

import re
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import contrast_failures, sign_in, theme_samples
from playwright.sync_api import expect
from test_phone_layout import check
from test_review_audits_round1_browser import show_help

from accounts.models import User
from desk.story import LEAD
from internal_audits import programme_services, services
from internal_audits.models import Audit, AuditStatus, Programme
from internal_audits.seed import _reported_audit
from nonconformance.seed import happened_at

pytestmark = pytest.mark.django_db(transaction=True)


def url(name, *args):
    return reverse("internal_audits:" + name, args=args)


def add_late_finding():
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    yesterday = timezone.now() - timedelta(days=1)
    with happened_at(yesterday):
        return services.record_finding(
            actor=User.objects.get(username=LEAD),
            audit=audit,
            expected_revision=audit.revision,
            statement="A synthetic receipt was missing its initials.",
            finding_class="Observation",
            requirement="Every receipt needs initials.",
            evidence="Synthetic receipt 4.",
            respond_by=services.laboratory_today(),
            reason="Document the inspection evidence.",
        )


def headers_for(programme):
    return {
        f"Audits against {programme.number}": [
            "Item",
            "Audits in the period",
            "Audited",
            "In progress",
            "Overdue",
            "Planned",
            "Due",
            "Not yet due",
        ],
        "Audits by performing laboratory": [
            "Performing laboratory",
            "Programme audits due",
            "Started",
            "Reports signed",
            "Findings in reports",
            "Responses past their date",
        ],
        "Audits by month": [
            "Month",
            "Started",
            "Reports signed",
            "Planned from a programme",
            "Planned from none",
        ],
        "Findings by class": ["Class", "Findings", "Closed", "Open"],
        "Findings by area": ["Area", "Findings", "Closed", "Open"],
        "Responses past their date": [
            "Class",
            "1 to 30 days",
            "31 to 90 days",
            "More than 90 days",
            "Total",
        ],
    }


def test_summary_headings_tables_labels_and_phone_cards(page, demo, view):
    add_late_finding()
    programme = Programme.objects.get()
    sign_in(page, "demo_technical", demo.password)
    response = page.goto(url("summary"))
    assert response.status == 200
    expect(page.get_by_role("heading", level=1, name="Audit summary")).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    assert page.evaluate("document.scrollingElement.scrollWidth") <= view.viewport["width"]
    assert not contrast_failures(theme_samples(page))
    if view.phone:
        problems = []
        check(page, "Audit summary", problems)
        assert not problems, problems

    toc = page.get_by_role("navigation", name="On this page")
    headers = headers_for(programme)
    for name, labels in headers.items():
        if view.phone:
            page.get_by_role("button", name="On this page").click()
            expect(page.get_by_role("dialog", name="On this page")).to_be_focused()
        expect(toc.get_by_role("link")).to_have_text(list(headers))
        toc.get_by_role("link", name=name, exact=True).click()
        heading = page.get_by_role("heading", level=2, name=name, exact=True)
        if view.phone:
            expect(toc).to_be_hidden()
        expect(heading).to_be_focused()
        expect(heading).to_be_in_viewport()
        table = page.get_by_role("table", name=name, exact=True)
        expect(table).to_be_visible()
        expect(table.locator("thead th[scope=col]")).to_have_text(labels)
        rows = table.locator("tbody tr, tfoot tr")
        assert rows.count() > 0
        for row in rows.all():
            expect(row.get_by_role("rowheader")).to_have_count(1)
        if view.phone:
            rendered = rows.evaluate_all(
                """rows => rows.map(row => ({
                    display: getComputedStyle(row).display,
                    labels: [...row.querySelectorAll('td')].map(cell =>
                        getComputedStyle(cell, '::before').content.replace(/^"|"$/g, ''))
                }))"""
            )
            assert rendered == [{"display": "block", "labels": labels[1:]}] * len(rendered)
        else:
            expect(table.get_by_role("columnheader")).to_have_text(labels)
            expect(rows.first).to_have_css("display", "table-row")
    months = page.get_by_role("table", name="Audits by month", exact=True)
    expect(months.locator("tbody tr")).to_have_count(12)
    expect(months.locator("tfoot th")).to_have_text("Twelve months")
    assert not page.console_errors


def test_phone_tables_keep_column_headers_available_to_assistive_technology(page, demo):
    add_late_finding()
    programme = Programme.objects.get()
    page.set_viewport_size({"width": 390, "height": 844})
    sign_in(page, "demo_technical", demo.password)
    page.goto(url("summary"))
    missing = {}
    for name, labels in headers_for(programme).items():
        table = page.get_by_role("table", name=name, exact=True)
        available = table.get_by_role("columnheader").all_text_contents()
        if available != labels:
            missing[name] = (len(available), len(labels))
    assert not missing, f"Phone column headers (exposed, expected): {missing}"


@pytest.mark.parametrize(
    ("account", "can_plan"), [("demo_technical", False), ("demo_supervisor", True)]
)
def test_list_actions_help_sidebar_and_overdue_destination(page, demo, account, can_plan):
    finding = add_late_finding()
    programme = Programme.objects.get()
    sign_in(page, account, demo.password)
    page.goto(url("list"))
    actions = page.locator(".vr-page-actions")
    links = ["Audit programmes", "Audit findings", "Audit summary"]
    expect(actions.get_by_role("link")).to_have_text(
        links + (["Plan an audit"] if can_plan else [])
    )
    panel = show_help(page, "list")
    expect(panel).to_contain_text("where Finding classes opens")
    panel.get_by_role("button", name="Close documentation").click()
    actions.get_by_role("link", name="Audit summary").click()
    expect(page).to_have_url(re.compile(r"/audits/summary/$"))
    current = page.locator('#vr-nav .vr-nav-section [aria-current="page"]')
    expect(current).to_have_text("Internal audits")
    expect(current).to_have_attribute("href", url("list"))
    expect(
        page.get_by_role("navigation", name="Breadcrumb").get_by_role(
            "link", name="Internal audits"
        )
    ).to_have_attribute("href", url("list"))
    for name, path in (("Audit programmes", "programme-list"), ("Audit findings", "finding-list")):
        expect(actions.get_by_role("link", name=name)).to_have_attribute("href", url(path))
    expect(page.get_by_role("link", name=programme.number, exact=True)).to_have_attribute(
        "href", url("programme-detail", programme.pk)
    )
    panel = show_help(page, "summary")
    expect(panel).to_contain_text("Show set to Response overdue")
    panel.get_by_role("button", name="Close documentation").click()

    page.get_by_role("link", name="Overdue findings").click()
    expect(page).to_have_url(re.compile(r"/findings/\?show=overdue$"))
    expect(page.locator("select[name=show]")).to_have_value("overdue")
    # Adapted (My work dashboard): the demonstration now has one response past its date, the
    # complaint handling audit's, beside the one this journey adds.
    expect(page.get_by_role("table", name="Audit findings").locator("tbody tr")).to_have_count(2)
    expect(
        page.get_by_role("link", name=f"{finding.audit.number}-F{finding.number}")
    ).to_be_visible()
    panel = show_help(page, "finding-list")
    expect(panel).to_contain_text("Select Finding classes to read them")
    panel.get_by_role("button", name="Close documentation").click()
    actions.get_by_role("link", name="Finding classes").click()
    expect(page.get_by_role("heading", name="Finding classes", level=1)).to_be_visible()
    expect(page.get_by_role("button", name="Save classes")).to_have_count(int(can_plan))
    panel = show_help(page, "classes")
    expect(panel).to_contain_text("from Finding classes on the Audit findings list")


def test_named_programme_area_is_distinguishable_from_unplanned_findings(page, demo):
    """Both rows are legal and count *different* findings. Their headings must distinguish them."""
    actor = User.objects.get(username=LEAD)
    reported = Audit.objects.get(status=AuditStatus.REPORTED)
    item = reported.coverage.get(removed_at=None).item
    programme_services.update_item(
        actor=actor,
        programme=item.programme,
        expected_revision=item.programme.revision,
        item=item,
        area="Planned from no programme",
        processes=item.processes,
        requirements=item.requirements,
        audits_due=item.audits_due,
        factors=item.factors,
        reason=item.reason,
        change_reason="Use the local area name.",
    )
    # Run the same synthetic reporting workflow without an item, through the audited services.
    users = {LEAD: actor, "demo_admin": User.objects.get(username="demo_admin")}
    _reported_audit(users, timezone.now(), reported.team, reported.manager)
    sign_in(page, "demo_technical", demo.password)
    page.goto(url("summary"))
    table = page.get_by_role("table", name="Findings by area", exact=True)
    labels = table.get_by_role("rowheader").all_text_contents()
    assert len(labels) == len(set(labels)), f"Different area groups have the same heading: {labels}"
