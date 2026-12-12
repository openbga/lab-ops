"""Read and download approval counts through the ordinary staff report routes."""

# ruff: noqa: F811 - shared request-form fixtures
from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
from zoneinfo import ZoneInfo

import pytest
from django.test import Client as BrowserClient
from django.urls import reverse
from django.utils import timezone

from approvals import workflow
from approvals.tests.test_runtime import correct, details, step
from core.models import AuditEvent
from desk.approval_reporting import REPORT_SLUGS, ApprovalReports
from desk.reporting import PAGE_SIZE, Table
from desk.story import happened_at
from request_forms.tests.conftest import (  # noqa: F401
    PATIENT_SENTINEL,
    admin,
    catalog,
    logistics,
    pickup,
    pickup_category,
    portal_user,
)
from request_forms.tests.test_values import portal_raise

from .test_report_pages import _read, _table

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 11, 1, 3, 30, tzinfo=UTC)
MONTH = "2026-10"


@pytest.fixture(autouse=True)
def reporting_zone(settings):
    settings.TIME_ZONE = "America/New_York"


def _page(client, **params):
    with happened_at(NOW):
        return client.get(reverse("desk:approval-reports"), params)


def _export(slug):
    return reverse("desk:approval-report-export", args=[slug])


def _download(client, slug="requests-form", **params):
    with happened_at(NOW):
        return client.post(_export(slug), params)


def test_month_navigation_links_and_empty_panels(client, admin):
    client.force_login(admin)
    with timezone.override(ZoneInfo("Asia/Tokyo")):
        page = _page(client)
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    period = page.context["period"]
    assert (period.start, period.end, period.current) == (
        date(2026, 10, 1),
        date(2026, 10, 31),
        True,
    )
    assert page.context["previous_month"] == "2026-09"
    assert page.context["next_month"] is None
    assert b"October 2026 to date" in page.content
    assert b"No activity this month" in page.content
    assert f'href="{reverse("desk:reports")}?month={MONTH}"'.encode() in page.content
    assert [anchor for anchor, _ in page.context["toc"]] == ["reporting-month", *REPORT_SLUGS]
    for slug in REPORT_SLUGS:
        assert f'id="{slug}"'.encode() in page.content
        assert f'action="{_export(slug)}"'.encode() in page.content

    with happened_at(NOW):
        desk = client.get(reverse("desk:reports"), {"month": "2026-09"})
    assert f'href="{reverse("desk:approval-reports")}?month=2026-09"'.encode() in desk.content
    archive = _page(client, month="2026-09")
    assert archive.context["next_month"] == MONTH
    assert not archive.context["period"].current


@pytest.mark.parametrize("month", ["2026-1", "2026-11", [MONTH, MONTH]])
def test_invalid_month_and_post_parameters_keep_existing_boundaries(client, admin, month):
    client.force_login(admin)
    page = _page(client, month=month)
    assert page.context["form"].errors["month"]
    assert b'aria-invalid="true"' in page.content
    assert all(f'action="{_export(slug)}"'.encode() not in page.content for slug in REPORT_SLUGS)

    response = _download(client, month=month)
    assert response.status_code == 400 and not response.streaming
    assert response.context["form"].errors["month"]
    assert response.context["page_title"] == "Request and approval counts"
    assert _download(client, month=MONTH, page=2).status_code == 400
    assert not AuditEvent.objects.filter(action="desk.report_exported").exists()


def test_approval_download_rechecks_the_current_staff_reader(
    client, agent, join, accessioning, clinic_portal
):
    membership = join(agent, accessioning, lead=True)
    client.force_login(agent)
    assert _page(client).status_code == _download(client, month=MONTH).status_code == 200
    membership.is_lead = False
    membership.save(update_fields=["is_lead"])
    assert _page(client).status_code == _download(client, month=MONTH).status_code == 403
    assert AuditEvent.objects.filter(action="desk.report_exported", actor=agent).count() == 1

    client.force_login(clinic_portal)
    assert _page(client).status_code == _download(client, month=MONTH).status_code == 403


def test_csv_requires_post_and_csrf_and_preserves_the_exact_total(admin, pickup, portal_user):
    number = pickup.fields.get(key="count")
    number.min_value = None
    number.whole_number = False
    number.save(update_fields=["min_value", "whole_number"])
    pickup.reporting_field = number
    pickup.save(update_fields=["reporting_field"])
    step(pickup, 1, admin)
    with happened_at(datetime(2026, 10, 5, 15, tzinfo=UTC)):
        ticket = portal_raise(
            portal_user, pickup, {"count": Decimal("-12.375"), "patient": PATIENT_SENTINEL}
        )
    with happened_at(datetime(2026, 10, 5, 17, tzinfo=UTC)):
        changed = workflow.decide(
            **details(ticket, admin), outcome="declined", reason="Private decision reason"
        )
    with happened_at(datetime(2026, 10, 6, 15, tzinfo=UTC)):
        correct(changed, admin, count=999)

    slug = "approval-totals"
    browser = BrowserClient(enforce_csrf_checks=True)
    browser.force_login(admin)
    assert browser.get(_export(slug)).status_code == 405
    assert _download(browser, slug, month=MONTH).status_code == 403
    page = _page(browser, month=MONTH)
    csrf = browser.cookies["csrftoken"].value
    unknown = _download(browser, "tickets-team", month=MONTH, csrfmiddlewaretoken=csrf)
    assert unknown.status_code == 404
    response = _download(browser, slug, month=MONTH, csrfmiddlewaretoken=csrf)
    data, rows = _read(response)
    table = _table(page, slug)
    assert rows == [list(table.headers), [str(cell) for cell in table.rows[0]]]
    assert rows[1][-2:] == ["1", "-12.375"]
    assert b"-12.375" in page.content
    expected_disposition = 'attachment; filename="desk-approval-totals-2026-10.csv"'
    assert response["Content-Disposition"] == expected_disposition
    for secret in (ticket.number, PATIENT_SENTINEL, "Private decision reason", "999"):
        assert secret.encode() not in data
    assert AuditEvent.objects.get(action="desk.report_exported", actor=admin).after == {
        "format": "csv",
        "month": MONTH,
        "report": slug,
        "row_count": 1,
        "sha256": sha256(data).hexdigest(),
    }


def test_table_pagination_keeps_the_month_and_returns_to_the_panel(client, admin, monkeypatch):
    source = ApprovalReports.tables

    def many_forms(reader, period, *, pages):
        tables = source(reader, period, pages=pages)
        first = tables[0]
        page = pages.get(first.slug, 1)
        rows = (
            tuple((f"Synthetic form {index}", 1) for index in range(PAGE_SIZE))
            if page == 1
            else ((f"Synthetic form {PAGE_SIZE}", 1),)
        )
        groups = PAGE_SIZE + 1
        paged = Table(
            first.slug, first.title, first.definition, first.headers, rows, groups, groups, page
        )
        return (paged, *tables[1:])

    monkeypatch.setattr(ApprovalReports, "tables", many_forms)
    client.force_login(admin)
    first = _page(client)
    assert b"?month=2026-10&amp;page-requests-form=2#requests-form" in first.content
    second = _page(client, month=MONTH, **{"page-requests-form": 2})
    assert _table(second, "requests-form").rows == ((f"Synthetic form {PAGE_SIZE}", 1),)
    assert b"Page 2 of 2" in second.content
