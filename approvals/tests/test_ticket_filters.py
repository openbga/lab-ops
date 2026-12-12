"""The approval result on ordinary ticket queues and in the client portal."""

# ruff: noqa: F811 - shared request form fixtures
import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from approvals import workflow
from approvals.selectors import client_state, work_tickets
from approvals.tests.test_runtime import details, step, threshold
from desk.models import SavedView, Status
from desk.services import change_status
from desk.tests.test_portal import main
from desk.tests.test_saved_views import make_view
from region_access.models import RegionPolicy
from request_forms.tests.conftest import (  # noqa: F401
    admin,
    agent,
    catalog,
    clinic,
    group,
    logistics,
    make_user,
    other_org,
    outsider,
    pickup,
    pickup_category,
    portal_user,
)
from request_forms.tests.test_values import portal_raise
from ticket_tasks.services import add

pytestmark = pytest.mark.django_db


def test_saved_counts_and_ticket_navigation_use_current_plan(client, admin, pickup, portal_user):
    absent = portal_raise(portal_user, pickup, {"count": 1})
    step(pickup, 1, admin, conditions=threshold(pickup))
    skipped = portal_raise(portal_user, pickup, {"count": 1})
    step(pickup, 2, admin)
    first = portal_raise(portal_user, pickup, {"count": 3})
    declined = portal_raise(portal_user, pickup, {"count": 3})
    workflow.decide(**details(declined, admin), outcome="declined", reason="Duplicate")
    approved = portal_raise(portal_user, pickup, {"count": 1})
    workflow.decide(**details(approved, admin), outcome="changes", reason="Changed date")
    second = portal_raise(portal_user, pickup, {"count": 3})
    workflow.decide(**details(second, admin), outcome="approved")
    withdrawn = portal_raise(portal_user, pickup, {"count": 3})
    withdrawn = workflow.decide(**details(withdrawn, admin), outcome="approved")
    workflow.withdraw(**details(withdrawn, admin), reason="No longer needed")
    expected = {
        "waiting": [first, second],
        "approved": [approved],
        "declined": [declined],
        "": [absent, skipped, withdrawn],
    }
    for state, tickets in expected.items():
        assert all(client_state(ticket) == state for ticket in tickets)
        if state:
            params = {"view": "all", "approval": state}
            assert make_view(admin, state, params, sort="number").filters == params
    bad = {"view": "all", "approval": "obsolete"}
    with pytest.raises(ValidationError):
        make_view(admin, "Invalid", bad)
    SavedView.objects.create(owner=admin, name="Retired", filters=bad)

    client.force_login(admin)
    url = reverse("desk:request-list")
    with CaptureQueriesContext(connection) as queries:
        page = client.get(url, {"view": "all"})
    # One combined queue count and one row query, irrespective of tickets and saved views.
    assert sum("approvals_current" in q["sql"] for q in queries) == 2
    assert {row: row.approval_state for row in page.context["page_obj"]} == {
        row: state for state, tickets in expected.items() for row in tickets
    }
    for saved in page.context["saved_views"]:
        state = saved["label"]
        assert f"approval={saved['view'].filters['approval']}" in saved["url"]
        listed = client.get(saved["url"])
        assert saved["count"] == listed.context["page_obj"].paginator.count
        if state == "Retired":
            assert saved["count"] == 0 and "approval" in listed.context["filter_form"].errors
            continue
        assert list(listed.context["page_obj"]) == expected[state]
        if state == "waiting":
            detail = client.get(
                reverse("desk:request-detail", args=[first.pk]),
                {"list": listed.context["list_query"]},
            )
            assert "approval=waiting" in detail.context["list_url"]
            assert client.get(detail.context["next_url"]).context["req"] == second


def test_assignment_only_access_does_not_extend_a_shared_queue(
    client, pickup, admin, agent, portal_user
):
    step(pickup, 1, agent)
    ticket = portal_raise(portal_user, pickup, {"count": 3})
    params = {"view": "all", "approval": "waiting"}
    make_view(admin, "Waiting", params, shared_with="everyone")
    RegionPolicy.objects.create(is_enabled=True)
    assert work_tickets(agent).filter(pk=ticket.pk).exists()
    client.force_login(agent)
    page = client.get(reverse("desk:request-list"), params)
    assert page.context["saved_views"][0]["count"] == 0
    assert not page.context["page_obj"]


def test_portal_shows_only_the_overall_result_beside_status(
    client, pickup, admin, portal_user, outsider
):
    step(pickup, 1, admin)
    step(pickup, 2, admin)
    ticket = portal_raise(portal_user, pickup, {"count": 1})
    ticket = change_status(
        actor=admin, request=ticket, expected_revision=ticket.revision, status=Status.WAITING_CLIENT
    )
    ticket = workflow.decide(**details(ticket, admin), outcome="changes", reason="PRIVATE-REASON")
    add(
        actor=admin,
        ticket=ticket,
        expected_revision=ticket.revision,
        title="PRIVATE-TASK",
        team=ticket.team,
    )
    ticket.refresh_from_db()
    listing = reverse("portal:request-list")
    detail = reverse("portal:request-detail", args=[ticket.number])
    client.force_login(outsider)
    assert ticket.number not in main(client.get(listing))
    assert client.get(detail).status_code == 404
    client.force_login(portal_user)

    def check(expected):
        for url in (listing, detail):
            text = main(client.get(url))
            assert "Waiting for you" in text
            for label in ("Waiting for a decision", "Approved", "Declined"):
                assert (label in text) == (label == expected)
            for hidden in (
                "Review 1",
                "Review 2",
                "Review the shipping request",
                "PRIVATE-REASON",
                "PRIVATE-TASK",
                "Approved with changes",
                admin.username,
            ):
                assert hidden not in text

    check("Waiting for a decision")
    last = details(ticket, admin)
    ticket = workflow.decide(**last, outcome="declined", reason="PRIVATE-REASON")
    check("Declined")
    ticket = workflow.ask_again(
        **details(ticket, admin, ticket.approval_attempts.get(pk=last["attempt_id"])),
        reason="PRIVATE-REASON",
    )
    check("Waiting for a decision")
    workflow.withdraw(**details(ticket, admin), reason="PRIVATE-REASON")
    check("")
