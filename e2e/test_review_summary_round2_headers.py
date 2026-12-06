"""The shared phone header rule on the summaries, programme coverage and populated records."""

import pytest
from django.urls import reverse
from helpers import sign_in
from playwright.sync_api import expect
from test_review_summary_round1_browser import add_late_finding

from internal_audits.models import Audit, AuditStatus, Programme
from nonconformance.models import CapaLink

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_phone_headers_stay_accessible_and_clipped_across_pages(page, demo, theme):
    add_late_finding()
    link = CapaLink.objects.filter(removed_at=None).earliest("pk")
    reported = Audit.objects.get(status=AuditStatus.REPORTED)
    programme = Programme.objects.get()
    pages = [
        ("internal_audits:summary", [], "months-heading"),
        ("nonconformance:summary", [], "months-heading"),
        ("internal_audits:programme-detail", [programme.pk], "coverage-heading"),
        ("internal_audits:detail", [reported.pk], "auditors-heading"),
        ("nonconformance:capa-detail", [link.capa_id], "nonconformances-heading"),
        ("nonconformance:detail", [link.nonconformance_id], "capa-heading"),
    ]
    page.set_viewport_size({"width": 390, "height": 844})
    page.emulate_media(color_scheme=theme)
    sign_in(page, "demo_technical", demo.password)
    for route, args, required_heading in pages:
        response = page.goto(reverse(route, args=args))
        assert response.status == 200, route
        expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
        assert page.evaluate("document.scrollingElement.scrollWidth <= innerWidth"), route
        tables = page.locator("main table.vr-table:not(.vr-table-scroll):visible").filter(
            has_not=page.locator("thead .vr-sort")
        )
        inspected = []
        for table in tables.all():
            head = table.locator("thead")
            # The record tables intentionally omit low-priority columns below 1366 px.
            labels = head.locator('th:not([data-vr-col-priority="low"])').all_text_contents()
            for low in table.locator("[data-vr-low]").all():
                expect(low).to_be_hidden()
            assert labels, (route, table.get_attribute("aria-labelledby"))
            expect(table.get_by_role("columnheader")).to_have_text([s.strip() for s in labels])
            # The header remains in the accessibility tree but the clipped box paints no pixels.
            expect(head).to_have_css("position", "absolute")
            expect(head).to_have_css("clip-path", "inset(50%)")
            row = table.locator("tbody tr").first
            expect(row).to_have_css("display", "block")
            inspected.append(table.get_attribute("aria-labelledby"))
        assert required_heading in inspected, (route, inspected)
    assert not page.console_errors


def test_sort_sheet_keeps_unsortable_columns_out_of_its_choices(page, demo):
    page.set_viewport_size({"width": 390, "height": 844})
    sign_in(page, "demo_technical", demo.password)
    assert page.goto(reverse("internal_audits:finding-list")).status == 200
    table = page.get_by_role("table", name="Audit findings")
    expect(table.locator('thead th[data-vr-col="state"]')).to_be_hidden()
    page.get_by_role("button", name="Filter and sort").click()
    sheet = page.get_by_role("dialog")
    expect(sheet.get_by_role("link", name="Class", exact=True)).to_be_visible()
    expect(sheet.get_by_role("link", name="State", exact=True)).to_have_count(0)
    expect(sheet.get_by_role("link", name="Records linked", exact=True)).to_have_count(0)
