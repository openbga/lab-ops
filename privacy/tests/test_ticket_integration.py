"""Ordinary ticket access and privacy work have distinct audiences."""

# ruff: noqa: F811 - shared request form fixtures
import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse

from approvals.tests.test_runtime import step
from audit_review.sources import ReviewScope
from audit_review.tests.conftest import review_permission
from core.models import AuditEvent, LabModule
from desk import emergency
from desk.models import EmergencyKind, EmergencyReason, EntryKind, RequestEntry
from desk.selectors import staff_requests
from locations.models import PerformingLaboratory, Region
from privacy.tests.test_disclosures import _export, case  # noqa: F401
from region_access.models import RegionGrant, RegionPolicy
from request_forms.tests.conftest import (  # noqa: F401
    admin,
    agent,
    capable,
    catalog,
    group,
    logistics,
    make_user,
    pickup,
    pickup_category,
)
from request_forms.tests.test_values import staff_raise
from teams.models import Team, TeamMembership, TeamPolicy
from ticket_tasks import services as tasks

pytestmark = pytest.mark.django_db


def test_accounting_export_belongs_only_in_scoped_audit_review(client, case):
    _export(case)
    event = AuditEvent.objects.get(action="privacy.accounting_exported")
    url = reverse("desk:request-history", args=[case.ticket.pk])

    def check_history(user, *, reviewable):
        client.force_login(user)
        response = client.get(url)
        assert response.status_code == 200
        events = response.context["events"]
        assert any(row.action == "external_link.attached" for row in events)
        assert event not in events
        assert ReviewScope(user).changes().filter(pk=event.pk).exists() is reviewable

    for user in (case.actor, case.admin):
        user.user_permissions.add(review_permission())
    check_history(case.admin, reviewable=False)
    check_history(case.actor, reviewable=True)
    LabModule.objects.filter(key="privacy").update(is_enabled=False)
    check_history(case.actor, reviewable=False)


def _contact_links(ticket, author):
    entry = RequestEntry.objects.create(
        request=ticket,
        author=author,
        kind=EntryKind.CONTACT,
        body="Example call.",
        contact_channel="phone",
        contact_direction="to_client",
        contact_outcome="spoke_with",
    )
    return [
        reverse("privacy:request-detail", args=[ticket.pk]),
        reverse("privacy:disclosure-ticket", args=[ticket.pk]),
        reverse("privacy:check-record", args=[ticket.pk]) + f"?contact={entry.pk}",
        reverse("privacy:incident-create") + f"?ticket={ticket.pk}",
    ]


def _assert_links(client, ticket, links, *, visible):
    page = client.get(reverse("desk:request-detail", args=[ticket.pk]))
    assert page.status_code == 200
    assert b"Example call." in page.content
    for link in links:
        assert (f'href="{link}"'.encode() in page.content) is visible, link


def test_module_switch_keeps_ticket_actions_subject_to_the_patient_grant(client, case):
    links = _contact_links(case.ticket, case.actor)
    client.force_login(case.admin)
    _assert_links(client, case.ticket, links, visible=False)
    LabModule.objects.filter(key="privacy").update(is_enabled=False)
    form = client.get(reverse("lab-module", args=["privacy"]))
    assert b"pages and menu entries their permissions allow" in form.content
    client.force_login(case.actor)
    _assert_links(client, case.ticket, links, visible=False)


@pytest.mark.parametrize("assignment", ["task", "approval"])
@pytest.mark.parametrize("limit", ["region", "team"])
def test_assignment_alone_does_not_offer_privacy_work(
    client, admin, agent, capable, pickup, assignment, limit
):
    LabModule.objects.create(key="privacy", is_enabled=True)
    worker = capable if limit == "region" else agent
    if limit == "team":
        agent.user_permissions.add(*capable.user_permissions.all())
    if assignment == "approval":
        step(pickup, 1, worker)
    ticket = staff_raise(admin, pickup, {"count": 1})
    links = _contact_links(ticket, admin)
    if assignment == "task":
        team = Team.objects.create(
            name="Remote",
            slug="remote",
            laboratory=PerformingLaboratory.objects.create(code="FAR", name="Elsewhere"),
        )
        TeamMembership.objects.create(team=team, user=worker)
        tasks.add(
            actor=admin,
            ticket=ticket,
            expected_revision=ticket.revision,
            title="Review pickup",
            team=team,
            assignee=worker,
        )
    client.force_login(worker)
    if limit == "region":
        _assert_links(client, ticket, links, visible=True)
        RegionGrant.objects.create(
            user=worker, region=Region.objects.create(name="Other"), granted_by=admin
        )
        RegionPolicy.objects.create(is_enabled=True)
    else:
        # Incident reporting requires a supervisor even before the team limit.
        _assert_links(client, ticket, links[:-1], visible=True)
        TeamPolicy.objects.create(is_enabled=True)
    assert not staff_requests(worker).filter(pk=ticket.pk).exists()
    _assert_links(client, ticket, links, visible=False)
    for link in links[:-1]:
        assert client.get(link).status_code == 404
    # Non-supervisors are refused before the incident form resolves a ticket.
    assert client.get(links[-1]).status_code == (403 if limit == "team" else 404)


def test_emergency_opening_does_not_offer_privacy_work(client, case, agent):
    agent.user_permissions.add(
        *Permission.objects.filter(
            codename__in=["view_patient_information", "use_emergency_access"]
        )
    )
    links = _contact_links(case.ticket, case.actor)
    emergency.start(
        actor=agent,
        ticket_id=case.ticket.pk,
        kind=EmergencyKind.RESTRICTED_TICKET,
        reason=EmergencyReason.OTHER,
        explanation="An urgent example request.",
    )
    client.force_login(agent)
    _assert_links(client, case.ticket, links, visible=False)
    TeamMembership.objects.create(user=agent, team=case.ticket.team)
    _assert_links(client, case.ticket, links[:-1], visible=True)
    _assert_links(client, case.ticket, links[-1:], visible=False)
