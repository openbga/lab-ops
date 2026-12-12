"""Synthetic private records, corrections and the current access behind audit rows."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth.models import Group, Permission
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from accounts.models import SignInEvent, User
from accounts.roles import REVIEW_CAPABILITY
from assistants.models import Activity
from audit_review.models import Source, UseKind, WorkspaceUse
from core.models import AccessKind, AccessRecord, AuditEvent, LabModule
from desk.models import Channel, ServiceRequest
from inbound.models import Activity as Call
from inbound.models import Connection, Scope, Token
from links.models import ExternalSystem
from privacy.models import (
    CheckMethod,
    Disclosure,
    Incident,
    IncidentRevision,
    PrivacyRequest,
    Verification,
)
from privacy.permissions import CAPABILITY
from region_access.models import RegionGrant, RegionPolicy
from retention.catalog import sources_for, target
from retention.services import change_hold, change_period
from retention.workspace import review
from taxonomy.models import RequestCategory
from teams.models import TeamMembership, ensure_default_team

pytestmark = pytest.mark.django_db


def _grant(user, codename):
    permission = Permission.objects.get(content_type__app_label="accounts", codename=codename)
    user.user_permissions.add(permission)
    return permission


@pytest.fixture
def admin():
    actor = User.objects.create(username="example-admin")
    actor.groups.add(Group.objects.get_or_create(name="admin")[0])
    LabModule.objects.create(key="privacy", is_enabled=True)
    return actor


@pytest.fixture
def ticket(admin):
    return ServiceRequest.objects.create(
        number="REQ-000123",
        category=RequestCategory.objects.create(key="example", name="Example"),
        team=ensure_default_team(),
        channel=Channel.PHONE,
        subject="Synthetic private subject",
        created_by=admin,
    )


def _hold(actor, source, row, held=True):
    return change_hold(
        actor=actor,
        source=source,
        record_id=str(row.pk),
        held=held,
        expected_revision=0 if held else 1,
        reason="Example review",
    )


def test_private_request_and_incident_keep_one_subject_and_recheck_scope(admin, ticket):
    request = dict(
        actor=admin,
        ticket=ticket,
        kind="access",
        received_on=timezone.localdate(),
        days=7,
        due_on=timezone.localdate() + timedelta(days=7),
    )
    PrivacyRequest.objects.create(**request, revision=1, action="register")
    incident = Incident.objects.create(ticket=ticket)
    standalone = Incident.objects.create()
    for row in (incident, standalone):
        IncidentRevision.objects.create(
            actor=admin,
            incident=row,
            revision=1,
            discovered_on=timezone.localdate(),
            description="Example incident",
            discovery="Example discovery",
        )
    assert not sources_for(admin, "privacy")
    with pytest.raises(Http404):
        _hold(admin, "privacy-requests", ticket)
    _grant(admin, CAPABILITY)
    [item] = review(admin, category="privacy", mode="all", q=ticket.number).page
    assert item.retained_on is None
    assert item.href == reverse("privacy:request-detail", args=[ticket.pk])
    _hold(admin, "privacy-requests", ticket)
    _hold(admin, "incidents", incident)
    _hold(admin, "incidents", standalone)
    PrivacyRequest.objects.create(
        **request,
        revision=2,
        action="notify",
        decided_by=admin,
        decision="Example decision",
        decided_at=timezone.now(),
        notified_on=timezone.localdate(),
    )
    [item] = review(admin, category="privacy", mode="held", source="privacy-requests").page
    assert item.reference == ticket.number and item.retained_on == timezone.localdate()

    RegionPolicy.objects.create(is_enabled=True)
    assert not review(admin, category="privacy", mode="held").page.paginator.count
    for source, row in (
        ("privacy-requests", ticket),
        ("incidents", incident),
        ("incidents", standalone),
    ):
        with pytest.raises(Http404):
            _hold(admin, source, row, False)
    TeamMembership.objects.create(user=admin, team=ticket.team)
    [linked] = review(admin, category="privacy", source="incidents", mode="held").page
    assert linked.reference == incident.number
    assert linked.href == reverse("privacy:incident-detail", args=[incident.pk])
    RegionGrant.objects.create(user=admin, granted_by=admin)
    assert review(admin, category="privacy", mode="held").page.paginator.count == 3
    LabModule.objects.filter(key="privacy").update(is_enabled=False)
    assert not sources_for(admin, "privacy")
    with pytest.raises(Http404):
        target(admin, "incidents", standalone.pk)


def test_corrections_move_the_review_date_but_keep_the_original_hold(admin, ticket):
    patient = _grant(admin, CAPABILITY)
    change_period(
        actor=admin,
        category="privacy",
        amount=1,
        unit="days",
        reason="Example",
        expected_revision=0,
    )
    disclosure = dict(
        ticket=ticket,
        actor=admin,
        disclosed_on=timezone.localdate() - timedelta(days=5),
        recipient="Example recipient",
        description="Private description",
        purpose="Example purpose",
    )
    check = dict(
        ticket=ticket,
        actor=admin,
        identity=CheckMethod.objects.create(kind="identity", name="Example identity"),
        authority=CheckMethod.objects.create(kind="authority", name="Example authority"),
    )
    with patch("django.utils.timezone.now", return_value=timezone.now() - timedelta(days=4)):
        original = Disclosure.objects.create(**disclosure)
        first = Verification.objects.create(**check)
        middle = Disclosure.objects.create(**disclosure, replaces=original, reason="Earlier edit")
    assert review(admin, category="privacy").page.paginator.count == 2
    _hold(admin, "disclosures", original)
    _hold(admin, "verifications", first)
    assert review(admin, category="privacy", mode="all").page.paginator.count == 2
    latest = Disclosure.objects.create(**disclosure, replaces=middle, reason="Final edit")
    Verification.objects.create(**check, replaces=first, reason="Updated check")
    with pytest.raises(Http404):
        target(admin, "disclosures", latest.pk)
    rows = review(admin, category="privacy", mode="held").page
    assert {row.reference for row in rows} == {f"Disclosure {original.pk}", f"Check {first.pk}"}
    assert all(row.retained_on == timezone.localdate() for row in rows)
    admin.user_permissions.remove(patient)
    assert not review(admin, category="privacy", mode="held", q=str(first.pk)).page.paginator.count
    with pytest.raises(Http404):
        _hold(admin, "verifications", first, False)
    admin.user_permissions.add(patient)
    _hold(admin, "disclosures", original, False)
    _hold(admin, "verifications", first, False)
    assert not review(admin, category="privacy").page.paginator.count


def _audit_examples(actor, ticket):
    connection = Connection.objects.create(
        system=ExternalSystem.objects.create(key="example", name="Example", kind="other"),
        account=User.objects.create_user(
            username="example-machine",
            email="machine@example.invalid",
            is_machine=True,
            is_active=False,
        ),
    )
    token = Token.objects.create(
        connection=connection,
        scopes=[Scope.LINKS],
        issued_by=actor,
        expires_at=timezone.now() + timedelta(days=7),
    )
    return {
        "changes": AuditEvent.objects.create(
            actor=actor,
            action="request.updated",
            object_type="desk.servicerequest",
            object_id=str(ticket.pk),
            reason="Private reason",
        ),
        "access": AccessRecord.objects.create(
            account=actor,
            capacity="laboratory",
            kind=AccessKind.TICKET,
            ticket_id=ticket.pk,
        ),
        "assistants": Activity.objects.create(
            account=actor,
            action="call",
            outcome="allowed",
            object_type="desk.servicerequest",
            object_id=str(ticket.pk),
        ),
        "inbound": Call.objects.create(
            token=token,
            operation="links.find",
            scope=Scope.LINKS,
            outcome="read",
            status=200,
            ticket_ids=[ticket.pk],
        ),
        "uses": WorkspaceUse.objects.create(
            account=actor,
            kind=UseKind.VIEWED,
            source=Source.ACCESS,
            filters={"ticket": str(ticket.pk)},
            rows=1,
        ),
        "sign-ins": SignInEvent.objects.create(
            user=actor, kind=SignInEvent.Kind.SIGNED_IN, address="192.0.2.1"
        ),
    }


def test_audit_lists_and_named_holds_follow_current_audit_review_access(admin, ticket):
    ticket.category.preset = "privacy"
    ticket.category.save(update_fields=["preset"])
    examples = _audit_examples(admin, ticket)
    assert not sources_for(admin, "audit")
    with pytest.raises(Http404):
        _hold(admin, "sign-ins", examples["sign-ins"])
    review_grant = _grant(admin, REVIEW_CAPABILITY)
    [item] = review(admin, category="audit", mode="all").page
    assert item.source.key == "sign-ins"
    patient_grant = _grant(admin, CAPABILITY)
    rows = review(admin, category="audit", mode="all").page
    assert {row.source.key: row.record_id for row in rows} == {
        source: str(record.pk) for source, record in examples.items()
    }
    for row in rows:
        assert row.retained_on == timezone.localdate()
        assert not row.href and row.reference.endswith(row.record_id)
    event = examples["changes"]
    _hold(admin, "changes", event)
    [item] = review(admin, category="audit", mode="held", q=str(event.pk)).page
    assert item.record_id == str(event.pk)
    admin.user_permissions.remove(patient_grant)
    assert not review(admin, category="audit", mode="held", q=str(event.pk)).page.paginator.count
    with pytest.raises(Http404):
        _hold(admin, "changes", event, False)
    admin.user_permissions.remove(review_grant)
    assert not sources_for(admin, "audit")
