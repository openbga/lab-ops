"""Staff ticket queues use current worked minutes in rows, filters, and saved views."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from clients.models import PortalAccess
from desk.models import SavedView
from work_time import services

from .test_contract import new_request
from .test_portal import main, raise_staff
from .test_saved_views import make_view

pytestmark = pytest.mark.django_db
WORK_NOTE = "Private work detail 927"


def _record(actor, ticket, minutes):
    ticket.refresh_from_db()
    return services.record(
        actor=actor,
        ticket=ticket,
        expected_revision=ticket.revision,
        worked_on=timezone.localdate(),
        minutes=minutes,
        work_note=WORK_NOTE,
    )


def _correct(actor, ticket, entry, minutes):
    ticket.refresh_from_db()
    return services.correct(
        actor=actor,
        ticket=ticket,
        expected_revision=ticket.revision,
        record_id=entry.pk,
        worked_on=entry.worked_on,
        minutes=minutes,
        reason="Correct the duration from my notes.",
    )


def _rows(page):
    return [(ticket.pk, ticket.worked_minutes) for ticket in page.context["page_obj"]]


def test_list_totals_sort_navigation_and_saved_filters(client, agent, category):
    longest = new_request(agent, category, subject="Escalation")
    shorter = new_request(agent, category, subject="Follow-up")
    cancelled = new_request(agent, category, subject="Cancelled work log")
    empty = new_request(agent, category, subject="No work log")
    original = _record(agent, longest, 130)
    corrected = _correct(agent, longest, original, 35)
    _correct(agent, longest, corrected, 26)
    _record(agent, longest, 26)
    _record(agent, shorter, 41)
    _correct(agent, cancelled, _record(agent, cancelled, 5), 0)

    client.force_login(agent)
    list_url = reverse("desk:request-list")
    with CaptureQueriesContext(connection) as queries:
        page = client.get(list_url, {"view": "all", "sort": "-time_worked"})
    assert _rows(page) == [(longest.pk, 52), (shorter.pk, 41), (cancelled.pk, 0), (empty.pk, 0)]
    assert sum('"work_time_timeentry"' in query["sql"] for query in queries) == 1
    assert b'data-vr-col="time_worked" data-vr-col-hidden' in page.content
    assert b'<td class="text-end">52</td>' in page.content
    assert WORK_NOTE not in main(page)

    positive = client.get(list_url, {"view": "all", "time_worked": "with", "sort": "time_worked"})
    assert _rows(positive) == [(shorter.pk, 41), (longest.pk, 52)]
    chip = next(
        chip for chip in positive.context["active_filters"] if chip["name"] == "time_worked"
    )
    assert chip["value"] == "With time"
    assert len(_rows(client.get(list_url + chip["remove_url"]))) == 4

    detail = client.get(
        reverse("desk:request-detail", args=[shorter.pk]),
        {"list": positive.context["list_query"]},
    )
    assert client.get(detail.context["next_url"]).context["req"] == longest
    assert "time_worked=with" in detail.context["list_url"]

    none = client.get(list_url, {"view": "all", "time_worked": "none"})
    assert _rows(none) == [(cancelled.pk, 0), (empty.pk, 0)]
    invalid = client.get(list_url, {"view": "all", "sort": "time_worked", "time_worked": "bad"})
    assert not _rows(invalid) and "time_worked" in invalid.context["filter_form"].errors

    save_url = reverse("desk:view-create")
    query = positive.context["list_query"]
    form = client.get(save_url, {"list": query})
    assert ("Time worked", "With time") in form.context["filters"]
    saved = client.post(
        save_url, {"name": "Time recorded", "shared_with": "private", "list": query}
    )
    assert saved.status_code == 302
    view = SavedView.objects.get()
    assert view.filters == {"view": "all", "time_worked": "with"}
    assert view.sort == "time_worked"
    reopened = client.get(saved["Location"])
    assert _rows(reopened) == [(shorter.pk, 41), (longest.pk, 52)]
    assert reopened.context["saved_views"][0]["count"] == 2

    changed = client.get(list_url, {"view": "all", "time_worked": "none", "saved": view.pk})
    assert _rows(changed) == [(cancelled.pk, 0), (empty.pk, 0)]
    assert _rows(client.get(changed.context["clear_url"])) == _rows(reopened)


def test_shared_time_filter_counts_only_readable_tickets(
    client, agent, make_user, category, privacy_category
):
    supervisor = make_user("queue_supervisor", "supervisor")
    open_ticket = new_request(supervisor, category)
    restricted = new_request(supervisor, privacy_category)
    _record(supervisor, open_ticket, 31)
    _record(supervisor, restricted, 73)
    make_view(
        supervisor,
        "Work recorded",
        {"view": "all", "time_worked": "with"},
        shared_with="everyone",
    )
    client.force_login(agent)
    page = client.get(reverse("desk:request-list"), {"view": "all", "time_worked": "with"})
    saved = page.context["saved_views"][0]
    assert saved["count"] == 1
    assert _rows(page) == _rows(client.get(saved["url"])) == [(open_ticket.pk, 31)]
    assert restricted.number not in main(page)


def test_portal_ticket_list_has_no_staff_time(client, agent, category, clinic_portal, clinic):
    PortalAccess.objects.create(user=clinic_portal, client=clinic, whole_organization=True)
    ticket = raise_staff(agent, category, clinic)
    _record(agent, ticket, 959)

    client.force_login(clinic_portal)
    assert client.get(reverse("desk:request-list"), {"time_worked": "with"}).status_code == 403
    page = client.get(
        reverse("portal:request-list"), {"time_worked": "none", "sort": "time_worked"}
    )
    assert ticket.number in main(page)
    assert all(secret not in main(page) for secret in ("Time worked", "959", WORK_NOTE))
