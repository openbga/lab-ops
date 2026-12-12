"""Desk reports at the staff URLs, including the download boundary and its audit event."""

import csv
from datetime import UTC, date, datetime
from hashlib import sha256
from io import StringIO
from zoneinfo import ZoneInfo

import pytest
from django.test import Client as BrowserClient
from django.urls import reverse
from django.utils import timezone

from clients.models import Client
from core.models import AuditEvent
from desk.models import ServiceRequest
from desk.reporting import PAGE_SIZE, REPORT_SLUGS
from desk.story import happened_at

from .test_contract import new_request

pytestmark = pytest.mark.django_db
# November has started in UTC and in the reader's zone, but not in the reporting calendar.
NOW = datetime(2026, 11, 1, 3, 30, tzinfo=UTC)
MONTH = "2026-10"
OPENED = datetime(2026, 10, 5, 15, tzinfo=UTC)
ACTION = "desk.report_exported"


@pytest.fixture(autouse=True)
def reporting_zone(settings):
    settings.TIME_ZONE = "America/New_York"


@pytest.fixture
def supervisor(make_user):
    return make_user("desk_supervisor", "supervisor")


def _page(client, **params):
    with happened_at(NOW):
        return client.get(reverse("desk:reports"), params)


def _export(slug="tickets-team"):
    return reverse("desk:report-export", args=[slug])


def _download(client, slug, **params):
    with happened_at(NOW):
        return client.post(_export(slug), params)


def _read(response):
    assert response.status_code == 200
    assert response.streaming
    assert "no-store" in response["Cache-Control"]
    data = b"".join(response.streaming_content)
    return data, list(csv.reader(StringIO(data.decode("utf-8-sig"))))


def _table(response, slug):
    return next(
        report["table"]
        for _, _, reports in response.context["sections"]
        for report in reports
        if report["table"].slug == slug
    )


def test_default_month_and_empty_period_are_explicit(client, supervisor):
    client.force_login(supervisor)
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
    assert all(f'action="{_export(slug)}"'.encode() in page.content for slug in REPORT_SLUGS)
    assert _table(page, "targets").rows == (
        ("First response", 0, 0, 0),
        ("Resolution", 0, 0, None),
    )
    assert _table(page, "elapsed").rows[0][1:] == (0, None, None)
    assert b"No duration" in page.content and b"Not applicable" in page.content

    archive = _page(client, month="2026-09")
    assert archive.context["next_month"] == MONTH
    assert not archive.context["period"].current
    assert b"September 2026" in archive.content
    assert b"September 2026 to date" not in archive.content


@pytest.mark.parametrize("month", ["2026-1", "2026-00", "2026-11", [MONTH, MONTH], ""])
def test_invalid_month_is_kept_without_figures_or_downloads(client, supervisor, month):
    client.force_login(supervisor)
    page = _page(client, month=month)
    assert page.context["form"].errors["month"]
    assert b'aria-invalid="true"' in page.content
    assert all(f'action="{_export(slug)}"'.encode() not in page.content for slug in REPORT_SLUGS)
    assert "no-store" in page["Cache-Control"]

    refused = _download(client, "tickets-team", month=month)
    assert refused.status_code == 400 and not refused.streaming
    assert "no-store" in refused["Cache-Control"]
    assert refused.context["form"].errors["month"]
    assert not AuditEvent.objects.filter(action=ACTION).exists()


def test_download_requires_post_and_csrf_and_records_the_exact_csv(
    supervisor, category, accessioning
):
    with happened_at(OPENED):
        ticket = new_request(supervisor, category, team=accessioning, subject="Internal example")
    client = BrowserClient(enforce_csrf_checks=True)
    client.force_login(supervisor)
    assert client.get(_export()).status_code == 405
    assert _download(client, "tickets-team", month=MONTH).status_code == 403
    assert not AuditEvent.objects.filter(action=ACTION).exists()
    page = _page(client, month=MONTH)
    response = _download(
        client, "tickets-team", month=MONTH, csrfmiddlewaretoken=client.cookies["csrftoken"].value
    )
    data, rows = _read(response)
    table = _table(page, "tickets-team")
    assert rows == [list(table.headers), [table.rows[0][0], str(table.rows[0][1])]]
    assert response["Content-Disposition"] == 'attachment; filename="desk-tickets-team-2026-10.csv"'
    assert ticket.subject.encode() not in data
    assert ticket.number.encode() not in data
    event = AuditEvent.objects.get(action=ACTION, actor=supervisor)
    assert event.after == {
        "format": "csv",
        "month": MONTH,
        "report": "tickets-team",
        "row_count": 1,
        "sha256": sha256(data).hexdigest(),
    }


def test_current_lead_scope_is_checked_again_and_admin_trends_exclude_restricted_tickets(
    client, make_user, agent, join, clinic_portal, category, privacy_category, accessioning, quality
):
    lead = join(agent, accessioning, lead=True)
    admin = make_user("desk_admin", "admin")
    with happened_at(OPENED):
        new_request(admin, category, team=accessioning)
        new_request(admin, privacy_category, team=accessioning)
        new_request(admin, category, team=quality)

    client.force_login(agent)
    assert _table(_page(client), "tickets-team").rows == ((accessioning.name, 1),)
    _, rows = _read(_download(client, "tickets-team", month=MONTH))
    assert rows == [["Team", "Tickets"], [accessioning.name, "1"]]
    _, service = _read(_download(client, "client-service", month=MONTH))
    assert service[1:] == [["No client organization", "1", "0", "0", "0", "0", "0", "0", "0"]]
    lead.is_lead = False
    lead.save(update_fields=["is_lead"])
    assert _page(client).status_code == 403
    assert _download(client, "tickets-team", month=MONTH).status_code == 403
    assert _download(client, "client-service", month=MONTH).status_code == 403
    assert AuditEvent.objects.filter(action=ACTION, actor=agent).count() == 2

    client.force_login(admin)
    assert _table(_page(client), "tickets-team").rows == ((accessioning.name, 1), (quality.name, 1))
    _, rows = _read(_download(client, "tickets-team", month=MONTH))
    assert rows == [["Team", "Tickets"], [accessioning.name, "1"], [quality.name, "1"]]
    _, service = _read(_download(client, "client-service", month=MONTH))
    assert service[1:] == [["No client organization", "2", "0", "0", "0", "0", "0", "0", "0"]]
    assert _download(client, "unknown", month=MONTH).status_code == 404

    client.force_login(clinic_portal)
    assert _page(client).status_code == 403
    assert _download(client, "tickets-team", month=MONTH).status_code == 403
    assert not AuditEvent.objects.filter(action=ACTION, actor=clinic_portal).exists()


def test_paginated_groups_keep_month_and_export_every_row(
    client, supervisor, category, accessioning
):
    organizations = Client.objects.bulk_create(
        [
            Client(name=f"Example client {index:03}", account_number=f"EX-{index}")
            for index in range(PAGE_SIZE + 1)
        ]
    )
    with happened_at(OPENED):
        ServiceRequest.objects.bulk_create(
            [
                ServiceRequest(
                    created_by=supervisor,
                    team=accessioning,
                    laboratory=accessioning.laboratory,
                    category=category,
                    client=organization,
                    subject="Example ticket",
                    channel="email",
                )
                for organization in organizations
            ]
        )
    client.force_login(supervisor)
    first = _page(client)
    assert len(_table(first, "tickets-client").rows) == PAGE_SIZE
    assert (
        b"?month=2026-10&amp;page-tickets-client=2#report-tickets-client-heading" in first.content
    )
    assert b"?month=2026-10&amp;page-client-service=2#client-service" in first.content
    second = _page(client, month=MONTH, **{"page-tickets-client": 2, "page-client-service": 2})
    assert _table(second, "tickets-client").rows == ((organizations[-1].name, 1),)
    assert _table(second, "tickets-client").total == PAGE_SIZE + 1
    _, rows = _read(_download(client, "tickets-client", month=MONTH))
    assert rows == [
        ["Client organization", "Tickets"],
        *([organization.name, "1"] for organization in organizations),
    ]
    service = _table(second, "client-service")
    assert service.rows == ((organizations[-1].name, 1, 0, 0, 0, 0, 0, 0, 0),)
    _, rows = _read(_download(client, service.slug, month=MONTH))
    assert rows == [
        list(service.headers),
        *([org.name, "1", "0", "0", "0", "0", "0", "0", "0"] for org in organizations),
    ]
