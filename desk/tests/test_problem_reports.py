"""Monthly ticket metadata on the staff directory, desk reports and audited CSV."""

import csv
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import StringIO

import pytest
from django.urls import reverse
from django.utils import timezone

from clients.models import Client, ClientSite
from core.models import AuditEvent
from desk.models import ServiceRequest
from desk.problem_reasons.models import ProblemReason
from desk.report_views import client_problem_panel
from desk.reporting import PAGE_SIZE, DeskReports
from desk.selectors import staff_requests
from desk.story import happened_at
from locations.models import PerformingLaboratory
from region_access.models import RegionPolicy
from taxonomy.models import RequestCategory
from teams.models import TeamPolicy

from .test_contract import set_status
from .test_report_pages import _table

pytestmark = pytest.mark.django_db
START = datetime(2026, 10, 1, 4, tzinfo=UTC)
NOW = datetime(2026, 11, 1, 3, 30, tzinfo=UTC)
MONTH = "2026-10"
SLUG = "problem-reasons"


@pytest.fixture
def admin(make_user):
    return make_user("reporter", "admin")


@pytest.fixture
def tickets(settings, admin, sample_category, accessioning, clinic):
    settings.TIME_ZONE = "America/New_York"

    def add(at=START, **kwargs):
        kwargs.setdefault("team", accessioning)
        kwargs.setdefault("category", sample_category)
        kwargs.setdefault("client", clinic)
        with happened_at(at):
            return ServiceRequest.objects.create(
                created_by=admin, channel="email", subject="Private ticket subject", **kwargs
            )

    return add


def detail(client, clinic, **params):
    with happened_at(NOW), timezone.override("Asia/Tokyo"):
        return client.get(reverse("clients:client-detail", args=[clinic.pk]), params)


def desk(client, **params):
    with happened_at(NOW):
        return _table(client.get(reverse("desk:reports"), params), SLUG)


def download(client):
    with happened_at(NOW):
        response = client.post(reverse("desk:report-export", args=[SLUG]), {"month": MONTH})
    assert response.status_code == 200
    data = b"".join(response.streaming_content)
    event = AuditEvent.objects.get(action="desk.report_exported")
    assert event.after["sha256"] == sha256(data).hexdigest()
    assert event.after["report"] == SLUG
    assert b"Private ticket subject" not in data
    return list(csv.reader(StringIO(data.decode("utf-8-sig"))))


def test_opening_month_and_current_identity(
    client, admin, tickets, sample_category, category, clinic, clinic_site, water
):
    reason = ProblemReason.objects.create(
        category=sample_category, name="Original", updated_by=admin
    )
    other = RequestCategory.objects.create(
        key="requisition-information", name="Requisition", parent=category.parent
    )
    tickets(START - timedelta(microseconds=1), problem_reason=reason)
    tickets(category=category)
    tickets(client=water)
    tickets(client=None)
    tickets(category=other)
    tickets(site=clinic_site, problem_reason=reason)
    set_status(tickets(site=clinic_site, problem_reason=reason), "closed")
    ProblemReason.objects.filter(pk=reason.pk).update(name="New label", revision=2)
    ProblemReason.objects.filter(pk=reason.pk).update(retired_at=NOW, revision=3)
    client.force_login(admin)
    page = detail(client, clinic)
    assert "no-store" in page["Cache-Control"]
    assert b"Original" not in page.content and b"Download CSV" not in page.content
    table = page.context["problem_report"]["table"]
    assert table.rows == (
        ("Main office (MAIN)", f"{category.parent.name} / {sample_category.name}", "New label", 2),
        ("No site", f"{category.parent.name} / Requisition", "No reason recorded", 1),
    )
    assert table.total == 3
    assert desk(client).total == 5
    assert detail(client, clinic, month="2026-09").context["problem_report"]["table"].total == 1
    invalid = detail(client, clinic, month="2026-11").context["problem_report"]
    assert invalid["form"].errors["month"] and "table" not in invalid


def test_restricted_eligible_category_excluded_for_every_reader(
    client, tickets, sample_category, admin, agent, join, accessioning, clinic, clinic_portal
):
    join(agent, accessioning, lead=True)
    reason = ProblemReason.objects.create(
        category=sample_category, name="Restricted-only marker", updated_by=admin
    )
    tickets(problem_reason=reason)
    RequestCategory.objects.filter(pk=sample_category.pk).update(is_restricted=True)
    for reader in (admin, agent):
        client.force_login(reader)
        assert desk(client).total == 0
        page = detail(client, clinic)
        assert page.context["total_requests"] == 1
        assert page.context["problem_report"]["table"].total == 0
        assert reason.name.encode() not in page.content
    assert len(download(client)) == 1
    client.force_login(clinic_portal)
    assert detail(client, clinic).status_code == 403


def test_client_ordinary_scope_and_desk_lead_scope(
    client, agent, join, accessioning, quality, clinic, tickets
):
    tickets()
    tickets(team=quality)
    join(agent, accessioning, lead=True)
    client.force_login(agent)
    assert desk(client).total == 1
    assert detail(client, clinic).context["problem_report"]["table"].total == 2
    TeamPolicy.objects.create(is_enabled=True)
    assert detail(client, clinic).context["problem_report"]["table"].total == 1
    RegionPolicy.objects.create(is_enabled=True)
    ServiceRequest.objects.filter(pk=tickets().pk).update(
        laboratory=PerformingLaboratory.objects.create(name="Elsewhere", code="ELSE")
    )
    assert detail(client, clinic).context["problem_report"]["table"].total == 1
    assert desk(client).total == 1


def test_pagination_keeps_distinct_clients_and_sites_and_exports_every_group(
    client, admin, clinic, tickets, django_assert_num_queries, rf
):
    sites = ClientSite.objects.bulk_create(
        [ClientSite(client=clinic, name="Same office") for _ in range(PAGE_SIZE + 1)]
    )
    for site in sites:
        tickets(site=site)
    tickets(client=Client.objects.create(name=clinic.name))
    client.force_login(admin)
    scope = staff_requests(admin)
    with happened_at(NOW), django_assert_num_queries(1):
        panel = client_problem_panel(rf.get("/"), clinic, scope)
    first = detail(client, clinic)
    assert first.context["problem_report"]["table"] == panel["table"]
    assert b"?month=2026-10&amp;page-problem-reasons=2#problem-reasons" in first.content
    page = {"month": MONTH, "page-problem-reasons": 2}
    second = detail(client, clinic, **page).context["problem_report"]["table"]
    assert len(second.rows) == 1 and second.total == PAGE_SIZE + 1
    assert second.rows[0][0] == f"Same office (site #{sites[-1].pk})"
    table = desk(client)
    assert table.group_count == PAGE_SIZE + 2
    reader = DeskReports(admin, now=NOW)
    with django_assert_num_queries(1):
        rows = tuple(reader.export(reader.month(START.date()), SLUG).rows)
    assert rows == table.rows + desk(client, **page).rows
    assert len(set(rows)) == len(rows)
    assert download(client) == [list(table.headers), *([*row[:-1], "1"] for row in rows)]
