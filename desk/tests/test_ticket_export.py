"""A copy of the applied staff queue with a fresh access decision and an attributed audit."""

import csv
import io
from decimal import Decimal
from hashlib import sha256

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent, UserPreference
from desk import exports
from desk.models import SavedView, ServiceRequest
from desk.selectors import openable_requests
from region_access.models import RegionGrant, RegionPolicy
from teams import services as teams
from teams.models import TeamPolicy
from ticket_tasks.models import Task

from .test_contract import new_request
from .test_emergency_restricted import grant, opened
from .test_preferences_in_session import committed
from .test_saved_views import make_view
from .test_ticket_tags import assign, retire
from .test_time_worked_list import _correct, _record

pytestmark = pytest.mark.django_db
ACTION = "desk.tickets_exported"


def _queue(client, **filters):
    return client.get(reverse("desk:request-list"), {"view": "all", **filters})


def _export(client, page):
    assert page.context["export_queue"] in page.text
    return client.post(reverse("desk:ticket-export"), {"queue": page.context["export_queue"]})


def _read(response):
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert response["Content-Disposition"] == 'attachment; filename="desk-tickets.csv"'
    data = b"".join(response.streaming_content)
    assert data.startswith(b"\xef\xbb\xbf")
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    assert tuple(rows.fieldnames) == exports.TICKET_COLUMNS
    return data, list(rows)


def test_filtered_download_has_fixed_safe_columns_and_audit(
    client, agent, category, clinic, clinic_contact, settings
):
    settings.TIME_ZONE = "UTC"
    clinic.name = '  ＝SUM(1,2) "Client"'
    clinic.save(update_fields=["name"])
    ticket = new_request(
        agent,
        category,
        client=clinic,
        contact=clinic_contact,
        subject="Sensitive inquiry",
        client_reference="REF-SECRET",
        first_entry_body="Internal notes",
    )
    _correct(agent, ticket, _record(agent, ticket, 12), 31)
    ticket.refresh_from_db()
    new_request(agent, category, subject="Separate inquiry")
    client.force_login(agent)
    with timezone.override("Pacific/Honolulu"):
        page = _queue(client, q="Sensitive", time_worked="with", sort="-time_worked")
        download = _export(client, page)
    event = AuditEvent.objects.get(action=ACTION)  # before any bytes leave the application
    assert event.actor == agent and event.request_ref == download["X-Request-ID"]
    data, rows = _read(download)
    assert rows == [
        {
            "Number": ticket.number,
            "Opened": ticket.created_at.isoformat(),
            "Updated": ticket.updated_at.isoformat(),
            "Status": "Open",
            "Priority": "Normal",
            "Team": ticket.team.name,
            "Region": "",
            "Performing laboratory": ticket.laboratory.name,
            "Category": category.name,
            "Client organization": "'" + clinic.name,
            "Channel": "Phone",
            "Minutes worked": "31",
        }
    ]
    assert event.after == {
        "report": "tickets",
        "format": "csv",
        "row_count": 1,
        "sha256": sha256(data).hexdigest(),
    }
    assert not event.before and not event.reason


def test_export_keeps_the_tag_filter_after_retirement(client, make_user, agent, category):
    from desk.tagging import services

    admin = make_user("tag_export_admin", "admin")
    tag = services.create(actor=admin, name="Delivery issue")
    ticket = new_request(agent, category)
    assign(agent, ticket, tag)
    new_request(agent, category)
    client.force_login(agent)
    page = _queue(client, tag=tag.pk)
    retire(admin, tag)
    data, rows = _read(_export(client, page))
    assert [row["Number"] for row in rows] == [ticket.number]
    assert tag.name.encode() not in data


def test_all_matching_pages_and_inherited_sort_are_preserved(client, agent, category):
    first = new_request(agent, category, subject="Applied")
    ServiceRequest.objects.bulk_create(
        [
            ServiceRequest(
                created_by=agent,
                team=first.team,
                laboratory=first.laboratory,
                category=category,
                number=f"REQ-EX-{i}",
                channel="email",
                subject="Applied",
            )
            for i in range(26)
        ]
    )
    new_request(agent, category, subject="Unrelated")
    pref = UserPreference.objects.create(
        user=agent, key="page:desk:request-list", value={"sort": "-number", "per_page": 25}
    )
    client.force_login(agent)
    page = _queue(client, page=2, q="Applied")
    assert len(page.context["page_obj"]) == 2
    pref.value["sort"] = "number"
    pref.save()
    with CaptureQueriesContext(connection) as queries:
        _, rows = _read(_export(client, page))
    assert [row["Number"] for row in rows] == [
        *(f"REQ-EX-{i}" for i in reversed(range(26))),
        first.number,
    ]
    assert sum('FROM "desk_servicerequest"' in query["sql"] for query in queries) == 1


def test_grouped_clock_sort_and_changed_region_access(client, agent, category, regional_network):
    network = regional_network
    first = new_request(network.admin, category, country="AU")
    second = new_request(network.admin, category, country="CA")
    client.force_login(agent)
    page = _queue(client, group_by="region", sort="clock")
    assert [item.pk for item in page.context["page_obj"]] == [second.pk, first.pk]
    _, rows = _read(_export(client, page))
    assert [row["Number"] for row in rows] == [second.number, first.number]
    RegionGrant.objects.create(
        user=agent, granted_by=network.admin, region=network.regions["NORTH"]
    )
    RegionPolicy.objects.create(is_enabled=True)
    _, rows = _read(_export(client, page))
    assert [row["Number"] for row in rows] == [second.number]


@pytest.mark.django_db(transaction=True)
def test_current_membership_and_one_reading_for_the_whole_export(
    client, agent, make_user, category, privacy_category, quality, join, monkeypatch
):
    supervisor = make_user("manager", "supervisor")
    membership = join(agent, quality)
    public = new_request(supervisor, category)
    restricted = new_request(supervisor, privacy_category)
    client.force_login(agent)
    page = _queue(client, sort="number")
    original = exports._ticket_rows

    def concurrent_change(tickets):
        committed(lambda: teams.remove_member(actor=supervisor, membership=membership))
        return original(tickets)

    with monkeypatch.context() as patch:
        patch.setattr(exports, "_ticket_rows", concurrent_change)
        _, rows = _read(_export(client, page))
    assert [row["Number"] for row in rows] == [public.number, restricted.number]
    _, current = _read(_export(client, page))
    assert [row["Number"] for row in current] == [public.number]


def test_saved_filters_and_sort_preserved_until_sharing_ends(
    client, agent, make_user, quality, join, category
):
    owner = make_user("owner", "supervisor")
    membership = join(agent, quality)
    first = new_request(owner, category, subject="A chosen")
    second = new_request(owner, category, subject="B chosen")
    new_request(owner, category, subject="Other")
    make_view(
        owner,
        "Team",
        {"view": "all", "q": "chosen", "unrestricted": "yes"},
        sort="-subject",
        shared_with="team",
        team=quality,
    )
    client.force_login(agent)
    url = _queue(client).context["saved_views"][0]["url"]
    page = client.get(url)
    _, rows = _read(_export(client, page))
    assert [row["Number"] for row in rows] == [second.number, first.number]
    teams.remove_member(actor=owner, membership=membership)
    assert _export(client, page).status_code == 400
    assert reverse("desk:ticket-export") not in client.get(url).text
    assert AuditEvent.objects.filter(action=ACTION).count() == 1


def test_invalid_or_changed_selection_never_falls_back_to_the_full_list(
    client, agent, make_user, category
):
    new_request(agent, category)
    former = make_user("former", "technical")
    client.force_login(agent)
    for filters in ({"status": "unknown"}, {"old_filter": "1"}, {"status": ["open", ""]}):
        assert reverse("desk:ticket-export") not in _queue(client, **filters).text
    retired = SavedView.objects.create(owner=agent, name="Old", filters={"obsolete": "1"})
    assert reverse("desk:ticket-export") not in _queue(client, saved=retired.pk).text
    page = _queue(client, person=former.pk)
    former.is_active = False
    former.save(update_fields=["is_active"])
    assert _export(client, page).status_code == 400
    url = reverse("desk:ticket-export")
    token = page.context["export_queue"]
    for data in (
        {},
        {"queue": token[:-1]},
        {"queue": [token, token]},
        {"queue": token, "q": "raw"},
    ):
        assert client.post(url, data).status_code == 400
    assert not AuditEvent.objects.filter(action=ACTION).exists()


def test_staff_only_own_queue_post_and_csrf(agent, clinic_portal, make_user):
    client = Client(enforce_csrf_checks=True)
    client.force_login(agent)
    page = _queue(client)
    url = reverse("desk:ticket-export")
    data = {"queue": page.context["export_queue"]}
    assert client.get(url).status_code == 405
    assert client.post(url, data).status_code == 403
    data["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
    assert _read(client.post(url, data))[1] == []
    ordinary = Client()
    for other, status in (
        (clinic_portal, 403),
        (make_user("no_role"), 403),
        (make_user("second", "technical"), 400),
    ):
        ordinary.force_login(other)
        assert ordinary.post(url, data).status_code == status
    assert AuditEvent.objects.filter(action=ACTION).count() == 1


def test_failed_audit_releases_no_download(client, agent, monkeypatch):
    client.force_login(agent)
    page = _queue(client)

    def fail(**kwargs):
        raise RuntimeError("No audit")

    monkeypatch.setattr(exports, "record_event", fail)
    with pytest.raises(RuntimeError, match="No audit"):
        _export(client, page)
    assert not AuditEvent.objects.filter(action=ACTION).exists()


@pytest.mark.parametrize("lead", ("=", "+", "-", "@", "\t", "\r", "\n", "＝", "＋", "－", "＠"))
def test_formula_cells_remain_text_after_spaces(lead):
    cell = f" \u2003{lead}label"
    assert exports._cell(cell) == "'" + cell


def test_only_calculated_decimal_totals_allow_numeric_signs():
    assert exports._cell(Decimal("-4.5000")) == "-4.5000"
    assert exports._cell(Decimal("1E+8")) == "100000000"
    assert exports._cell("-4.5000") == "'-4.5000"
    assert exports._cell(Decimal("-Infinity")) == "'-Infinity"


def test_emergency_opening_does_not_extend_the_export(client, agent, privacy_category, make_user):
    supervisor = make_user("emergency_owner", "supervisor")
    ticket = new_request(supervisor, privacy_category)
    grant(agent, "use_emergency_access")
    opened(agent, ticket)
    assert openable_requests(agent).filter(pk=ticket.pk).exists()
    client.force_login(agent)
    assert _read(_export(client, _queue(client)))[1] == []


def test_temporary_task_access_does_not_extend_the_export(client, agent, category, quality, join):
    ticket = new_request(agent, category)
    join(agent, quality)
    Task.objects.create(ticket=ticket, title="Check address", team=quality, created_by=agent)
    TeamPolicy.objects.create(is_enabled=True)
    assert openable_requests(agent).filter(pk=ticket.pk).exists()
    client.force_login(agent)
    assert _read(_export(client, _queue(client)))[1] == []
