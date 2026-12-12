"""Audit metadata about protected records follows today's access to those records."""

import pytest
from django.contrib.auth.models import Permission

from audit_review.models import Source, UseKind, WorkspaceUse
from audit_review.sources import ReviewScope, records_for
from core.models import LabModule
from desk.models import Channel, ServiceRequest
from privacy.models import CheckMethod, Incident, Verification
from taxonomy.models import RequestCategory
from teams.models import TeamMembership, ensure_default_team

from .conftest import review_permission
from .test_workspace import event, read, url

pytestmark = pytest.mark.django_db


def _grant(user):
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )


@pytest.fixture
def private_ticket(agent):
    LabModule.objects.create(key="privacy", is_enabled=True)
    group = RequestCategory.objects.create(key="privacy-requests", preset="privacy", name="Private")
    category = RequestCategory.objects.create(
        parent=group, key="privacy-access", preset="privacy", name="Access", is_restricted=True
    )
    return ServiceRequest.objects.create(
        category=category,
        team=ensure_default_team(),
        channel=Channel.PHONE,
        created_by=agent,
    )


def test_private_ticket_changes_reads_and_old_filters_need_current_access(
    reviewer, agent, private_ticket, make_ticket, clinic
):
    ordinary = make_ticket(clinic)
    ordinary.category.is_restricted = True
    ordinary.category.save(update_fields=["is_restricted"])
    public_event = event(agent, ordinary)
    private_event = event(agent, private_ticket)
    private_read = read(agent, private_ticket)
    use = WorkspaceUse.objects.create(
        account=reviewer,
        kind=UseKind.VIEWED,
        source=Source.ACCESS,
        filters={"ticket": str(private_ticket.pk)},
        rows=1,
    )
    agent.user_permissions.add(review_permission())
    _grant(agent)
    for user in (reviewer, agent):
        scope = ReviewScope(user)
        assert records_for(Source.CHANGES, scope).filter(pk=public_event.pk).exists()
        assert not records_for(Source.CHANGES, scope).filter(pk=private_event.pk).exists()
        assert not records_for(Source.ACCESS, scope).filter(pk=private_read.pk).exists()
        assert not records_for(Source.USES, scope).filter(pk=use.pk).exists()
    TeamMembership.objects.create(user=agent, team=private_ticket.team)
    _grant(reviewer)
    for user in (reviewer, agent):
        scope = ReviewScope(user)
        assert records_for(Source.CHANGES, scope).filter(pk=private_event.pk).exists()
        assert records_for(Source.ACCESS, scope).filter(pk=private_read.pk).exists()
        assert records_for(Source.USES, scope).filter(pk=use.pk).exists()
    LabModule.objects.filter(key="privacy").update(is_enabled=False)
    reviewer.user_permissions.remove(Permission.objects.get(codename="view_patient_information"))
    assert not ReviewScope(reviewer).changes().filter(pk=private_event.pk).exists()


def test_private_event_on_ordinary_ticket_and_more_restricted_incident(
    reviewer, agent, private_ticket, make_ticket, clinic
):
    ordinary = make_ticket(clinic)
    check = Verification.objects.create(
        actor=reviewer,
        ticket=ordinary,
        identity=CheckMethod.objects.create(kind="identity", name="Return call"),
        authority=CheckMethod.objects.create(kind="authority", name="Authority checked"),
    )
    verified = event(reviewer, check, action="privacy.verified")
    incident = event(
        reviewer, Incident.objects.create(ticket=ordinary), action="privacy.incident_created"
    )
    private = [verified.pk, incident.pk]

    def actions(user):
        return set(
            ReviewScope(user).changes().filter(pk__in=private).values_list("action", flat=True)
        )

    assert not actions(reviewer)
    _grant(reviewer)
    assert actions(reviewer) == {verified.action, incident.action}
    _grant(agent)
    agent.user_permissions.add(review_permission())
    assert actions(agent) == {verified.action}
    LabModule.objects.filter(key="privacy").update(is_enabled=False)
    assert not actions(reviewer)


def test_revocation_removes_private_rows_from_people_choices_and_previously_offered_exports(
    client,
    reviewer,
    agent,
    private_ticket,
):
    _grant(reviewer)
    event(agent, private_ticket, action="private.updated", request_ref="private-change")
    read(agent, private_ticket, request_ref="private-read")
    client.force_login(reviewer)
    changes = client.get(url("changes"))
    access = client.get(url("access"))
    assert b"private-change" in changes.content
    assert b"private-read" in access.content
    assert client.get(url("people")).context["summary"].totals["tickets"] == 1
    reviewer.user_permissions.remove(Permission.objects.get(codename="view_patient_information"))
    for page, marker in ((changes, b"private-change"), (access, b"private-read")):
        export = client.get(page.context["export_url"])
        assert export.status_code == 200
        assert marker not in export.content
    choices = client.get(url("changes")).context["filter_form"].fields["action"].choices
    assert "private.updated" not in dict(choices)
    assert client.get(url("people")).context["summary"].totals["tickets"] == 0
