"""Ticket-dependent history follows the reviewer's access on each new reading."""

import pytest

from accounts.roles import ALL_TEAMS_CAPABILITY
from assistants.models import Activity
from audit_review import access_reviews
from audit_review.models import Source
from audit_review.sources import ReviewScope, records_for
from core.models import AuditEvent
from region_access.models import RegionGrant, RegionPolicy
from teams.models import TeamMembership, TeamPolicy

from .conftest import review_permission
from .test_access_report import capability
from .test_access_reviews import sign
from .test_workspace import event, export_rows, read, url

pytestmark = pytest.mark.django_db


def test_team_policy_rechecks_history_filters_earlier_exports_and_counts(
    client, agent, clinic, make_ticket, reviewer
):
    ticket = make_ticket(clinic)
    agent.user_permissions.add(review_permission())
    read(reviewer, ticket, request_ref="team-read")
    event(reviewer, ticket.entries.first(), action="team_example", request_ref="team-entry")
    Activity.objects.create(
        account=reviewer,
        action=Activity.Action.CALL,
        outcome=Activity.Outcome.ALLOWED,
        operation="get_ticket",
        object_type=ticket._meta.label_lower,
        object_id=str(ticket.pk),
        request_ref="team-lookup",
    )
    Activity.objects.create(
        account=reviewer,
        action=Activity.Action.CALL,
        outcome=Activity.Outcome.ALLOWED,
        operation="search_tickets",
        row_count=37,
    )
    client.force_login(agent)
    pages = {
        source: client.get(url(source)) for source in ("changes", "access", "assistants", "people")
    }
    assert b"team-entry" in pages["changes"].content
    assert b"team-lookup" in pages["assistants"].content
    assert b"37 rows" in pages["assistants"].content
    assert pages["people"].context["summary"].totals["tickets"] == 1
    assert client.get(url("access", ticket=ticket.number)).context["total"] == 1

    TeamPolicy.objects.create(is_enabled=True)
    assert ReviewScope(agent).enabled
    for source in (Source.CHANGES, Source.ACCESS, Source.ASSISTANTS, Source.USES):
        assert not records_for(source, None).exists()
    for page in pages.values():
        export = client.get(page.context["export_url"])
        assert export.status_code == 200
        assert ticket.number.encode() not in export.content
        assert b"team-" not in export.content
    actions = client.get(url("changes", organization=clinic.pk)).context["filter_form"]
    assert "team_example" not in dict(actions.fields["action"].choices)
    assert "ticket" in client.get(url("access", ticket=ticket.number)).context["filter_form"].errors
    assert ticket.number.encode() not in client.get(url("uses-export")).content
    header, only = export_rows(client.get(url("assistants-export")))
    assert only[header.index("Record or rows")] == "Not shown"
    totals = client.get(url("people")).context["summary"].totals
    assert totals["tickets"] == totals["changes"] == 0

    TeamMembership.objects.create(user=agent, team=ticket.team)
    assert b"team-entry" in client.get(pages["changes"].context["export_url"]).content
    assert b"team-read" in client.get(url("access-export")).content
    assert b"team-lookup" in client.get(url("assistants-export")).content
    assert client.get(url("people")).context["summary"].totals["tickets"] == 1


def test_review_across_teams_respects_category_and_location(
    client, agent, reviewer, clinic, make_ticket
):
    ticket = make_ticket(clinic)
    read(reviewer, ticket, request_ref="team-read")
    agent.user_permissions.add(review_permission(), capability(ALL_TEAMS_CAPABILITY))
    client.force_login(agent)
    TeamPolicy.objects.create(is_enabled=True)
    assert b"team-read" in client.get(url("access-export")).content
    RegionPolicy.objects.create(is_enabled=True)
    assert b"team-read" not in client.get(url("access-export")).content
    RegionGrant.objects.create(user=agent, granted_by=reviewer)
    assert b"team-read" in client.get(url("access-export")).content
    ticket.category.is_restricted = True
    ticket.category.save(update_fields=["is_restricted"])
    assert b"team-read" not in client.get(url("access-export")).content
    TeamMembership.objects.create(user=agent, team=ticket.team)
    assert b"team-read" in client.get(url("access-export")).content


def test_audit_examined_events_follow_the_ticket_on_add_and_removal(
    agent, reviewer, clinic, make_ticket
):
    ticket = make_ticket(clinic)
    agent.user_permissions.add(review_permission())
    for action, side in (("added", "after"), ("removed", "before")):
        for data in ({"kind": "ticket", "request_id": ticket.pk}, {"kind": "document"}):
            AuditEvent.objects.create(
                actor=reviewer,
                action=f"internal_audit.examined_{action}",
                object_type="internal_audits.audit",
                object_id="1",
                **{side: data},
            )
    TeamPolicy.objects.create(is_enabled=True)
    changes = records_for(Source.CHANGES, ReviewScope(agent)).filter(
        object_type="internal_audits.audit"
    )
    assert changes.count() == 2
    assert not changes.filter(after__kind="ticket").exists()
    assert not changes.filter(before__kind="ticket").exists()
    TeamMembership.objects.create(team=ticket.team, user=agent)
    assert changes.count() == 4


def test_all_teams_grant_stays_in_signed_review_after_removal(agent, reviewer):
    grant = capability(ALL_TEAMS_CAPABILITY)
    agent.user_permissions.add(grant)
    signed = sign(reviewer)
    item = signed.items.get(account=agent, kind="capability", code=ALL_TEAMS_CAPABILITY)
    assert item.label == "Can access tickets across teams"
    assert access_reviews.still_held([item]) == {item.pk: True}
    agent.user_permissions.remove(grant)
    assert access_reviews.still_held([item]) == {item.pk: False}
    assert access_reviews.intact(signed)
