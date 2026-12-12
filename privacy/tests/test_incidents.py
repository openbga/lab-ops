"""Incident history, independent grants, ordinary ticket scope and minimal audit records."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core import modules
from core.models import AuditEvent
from desk.models import ServiceRequest
from links.models import ExternalSystem
from links.services import add_link
from nonconformance.capa_services import raise_capa
from nonconformance.services import raise_nonconformance
from privacy import incident_selectors as selectors
from privacy.incident_services import record_incident
from privacy.models import Incident, IncidentRecord, IncidentRevision
from privacy.permissions import CAPABILITY
from region_access import services as regions
from taxonomy.models import RequestCategory
from teams.models import TeamMembership, ensure_default_team

pytestmark = pytest.mark.django_db


def person(name, role="supervisor", patient=True):
    user = User.objects.create(username=name, email=f"{name}@example.invalid")
    user.groups.add(Group.objects.get_or_create(name=role)[0])
    if patient:
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label="accounts", codename=CAPABILITY)
        )
    return user


def switch(admin, key, revision=0):
    modules.set_enabled(
        actor=admin,
        key=key,
        enabled=revision != 1,
        expected_revision=revision,
        reason="Example policy",
    )


@pytest.fixture
def admin():
    admin = person("settings", "admin", patient=False)
    switch(admin, "privacy")
    return admin


@pytest.fixture
def actor(admin):
    return person("reviewer")


@pytest.fixture
def ticket(actor):
    return ServiceRequest.objects.create(
        number="REQ-000123",
        category=RequestCategory.objects.create(key="example", name="Example", is_restricted=True),
        channel="phone",
        subject="Example",
        team=ensure_default_team(),
        created_by=actor,
    )


@pytest.fixture
def details():
    return dict(
        description="Training envelope misdirected",
        discovery="Desk reported a mismatch",
        discovered_on=timezone.localdate() - timedelta(days=2),
    )


def url(name, *args):
    return reverse(f"privacy:incident-{name}", args=args)


def test_live_role_capability_and_switch(client, admin, actor, details):
    row = record_incident(actor=actor, details=details)
    admin.is_superuser = True
    admin.save()
    for user in (admin, person("worker", "technical")):
        client.force_login(user)
        for path in (
            url("list"),
            url("create"),
            url("detail", row.incident_id),
            url("update", row.incident_id),
        ):
            assert client.get(path).status_code == 403
        with pytest.raises(PermissionDenied):
            record_incident(actor=user, details=details)
    client.force_login(actor)
    switch(admin, "privacy", 1)
    assert client.get(url("detail", row.incident_id)).status_code == 404
    with pytest.raises(Http404):
        record_incident(actor=actor, details=details)
    switch(admin, "privacy", 2)
    assert selectors.latest(actor).get() == row
    actor.user_permissions.clear()
    with pytest.raises(PermissionDenied):
        selectors.latest(actor)


def test_standalone_requires_every_region_and_ticket_follows_current_access(
    client, admin, actor, ticket, details, regional_network
):
    standalone = record_incident(actor=actor, details=details)
    linked = record_incident(actor=actor, details=details, ticket_id=ticket.pk)
    for user in (admin, actor, regional_network.admin):
        regions.add_grant(
            actor=admin,
            user_id=user.pk,
            region_id=regional_network.regions["NORTH"].pk,
            reason="Northern work",
        )
    regions.set_policy(actor=admin, is_enabled=True, expected_revision=1, reason="Ready")
    client.force_login(actor)
    assert not selectors.latest(actor).exists()
    for row in (standalone, linked):
        assert client.get(url("detail", row.incident_id)).status_code == 404
        with pytest.raises(Incident.DoesNotExist):
            record_incident(actor=actor, incident_id=row.incident_id, details=details)
    with pytest.raises(PermissionDenied):
        record_incident(actor=actor, details=details)
    TeamMembership.objects.create(team=ticket.team, user=actor)
    assert selectors.latest(actor).get() == linked
    wide = person("all-sites")
    regions.add_grant(actor=admin, user_id=wide.pk, region_id=None, reason="All work")
    assert selectors.latest(wide).count() == 2


def test_discovery_response_and_assessment_validation(actor, details):
    day = details["discovered_on"]
    for invalid in (
        {"discovered_on": timezone.localdate() + timedelta(days=1)},
        {"discovered_on": "invalid"},
        {"contained_on": day},
        {"mitigation": "Recovered"},
        {"conclusion": "Incomplete"},
        {"individuals_on": day - timedelta(days=1)},
        {"media_on": day + timedelta(days=3)},
    ):
        with pytest.raises(ValidationError):
            record_incident(actor=actor, details=details | invalid)
    assert not Incident.objects.exists()


def test_corrections_are_attributed_and_do_not_reassign_unchanged_assessment(actor, details):
    details.update(
        information="Synthetic order codes",
        recipient="Another training desk",
        acquisition="Unopened",
        risk_reduction="Returned sealed",
        conclusion="Exercise complete",
    )
    row = record_incident(actor=actor, details=details)
    other = person("second")
    update = dict(
        actor=other,
        incident_id=row.incident_id,
        expected_revision=1,
        details=details | {"secretary_on": timezone.localdate()},
    )
    with pytest.raises(ValidationError, match="reason"):
        record_incident(**update)
    changed = record_incident(**update, reason="Entered notice date")
    assert changed.assessed_by == actor and changed.assessed_at == row.assessed_at
    with pytest.raises(ValidationError, match="changed"):
        record_incident(**update, reason="Stale")
    corrected = record_incident(
        **(
            update
            | {
                "expected_revision": 2,
                "details": details | {"conclusion": "Second review completed"},
            }
        ),
        reason="Reassessment",
    )
    assert corrected.assessed_by == other and corrected.assessed_at >= row.assessed_at
    assert list(selectors.history(actor, row.incident_id)) == [row, changed, corrected]
    for model in (Incident, IncidentRevision):
        with pytest.raises(DatabaseError), transaction.atomic():
            model.objects.all().update(id=12)
    for event in AuditEvent.objects.filter(object_type="privacy.incident"):
        assert not event.reason and not event.before and set(event.after) == {"revision"}


def test_ticket_links_scoped_and_immutable(actor, ticket, details):
    system = ExternalSystem.objects.create(key="orders", name="Order desk")

    def attach(kind, key):
        return add_link(
            actor=actor,
            system=system,
            request_id=ticket.pk,
            record_type=kind,
            identifier=key,
            display_label="Test record",
        )[0]

    order = attach("order", "TEST-ORDER")
    patient = attach("patient", "TEST-PERSON")
    ticket.refresh_from_db()
    options = dict(actor=actor, details=details, ticket_id=ticket.pk, system_ids=[system.pk])
    with pytest.raises(ValidationError):
        record_incident(**options, attachment_ids=[patient.pk])
    with pytest.raises(ValidationError):
        record_incident(actor=actor, details=details, attachment_ids=[order.pk])
    with pytest.raises(ValidationError, match="changed"):
        record_incident(**options, ticket_revision=ticket.revision - 1)
    row = record_incident(**options, attachment_ids=[order.pk])
    assert row.records.count() == 2
    with pytest.raises(DatabaseError), transaction.atomic():
        IncidentRecord.objects.create(revision=row, attachment=patient)
    with pytest.raises(DatabaseError), transaction.atomic():
        row.records.all().delete()


def test_corrective_work_preserved_and_hidden_while_off(client, admin, actor, details):
    switch(admin, "nonconformance")
    nc = raise_nonconformance(
        actor=actor, title="Review", description="Example", source="internal", severity="minor"
    )
    capa = raise_capa(actor=actor, title="New handoff", problem="Practice", origin="other")
    row = record_incident(actor=actor, details=details, quality=nc.number)
    assert row.nonconformance == nc
    client.force_login(actor)
    path = url("detail", row.incident_id)
    assert nc.number in client.get(path).content.decode()
    switch(admin, "nonconformance", 1)
    assert nc.number not in client.get(path).content.decode()
    assert "quality" not in client.get(url("update", row.incident_id)).context["form"].fields
    update = dict(
        actor=actor,
        incident_id=row.incident_id,
        expected_revision=1,
        details=details | {"outcome": "Recorded"},
        reason="Work continued",
    )
    with pytest.raises(Http404):
        record_incident(**update, quality=capa.number)
    assert record_incident(**update).nonconformance_id == nc.pk
    switch(admin, "nonconformance", 2)
    second = record_incident(**(update | {"expected_revision": 2}), quality=capa.number)
    assert second.capa == capa and second.nonconformance is None
    assert capa.number in client.get(path).content.decode()


def test_atomic_audit(actor, details, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("Unavailable")

    monkeypatch.setattr("privacy.incident_services.record_event", fail)
    with pytest.raises(RuntimeError):
        record_incident(actor=actor, details=details)
    assert not Incident.objects.exists()


def test_year_uses_latest_discovery_and_history_stays_available(client, actor, ticket, details):
    client.force_login(actor)
    create = url("create") + f"?ticket={ticket.pk}"
    data = details | {"ticket_revision": ticket.revision}
    assert client.post(create, data).status_code == 302
    incident = Incident.objects.get()
    assert incident.ticket == ticket
    detail = url("detail", incident.pk)
    update = url("update", incident.pk)
    revised_day = details["discovered_on"] - timedelta(days=366)
    data.update(discovered_on=revised_day, expected_revision=1, reason="Date from exercise log")
    assert client.post(update, data).url == detail
    stale = client.post(update, data)
    assert "record changed" in stale.content.decode()
    assert stale.context["form"]["reason"].value() == data["reason"]
    for term in (ticket.number, incident.number):
        response = client.get(url("list"), {"q": term, "year": revised_day.year})
        assert incident.number in response.content.decode()
        assert details["description"] not in response.content.decode()
    for year in (details["discovered_on"].year, "invalid"):
        assert incident.number not in client.get(url("list"), {"year": year}).content.decode()
    prior = client.get(detail, {"revision": 1})
    assert prior.context["row"].discovered_on == details["discovered_on"]
    assert update not in prior.content.decode()
    assert "no-store" in prior["Cache-Control"]
    assert AuditEvent.objects.filter(
        actor=actor, action="privacy.incident_opened", after={"revision": 1}
    ).exists()


@pytest.mark.django_db(transaction=True)
def test_two_simultaneous_corrections_append_only_one_revision(actor, details):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import connections

    row = record_incident(actor=actor, details=details)
    ready = Barrier(2)

    def save(outcome):
        try:
            ready.wait(timeout=10)
            record_incident(
                actor=actor,
                details=details | {"outcome": outcome},
                incident_id=row.incident_id,
                expected_revision=1,
                reason="Response received",
            )
            return True
        except ValidationError as exc:
            assert "record changed" in str(exc)
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as staff:
        assert sorted(staff.map(save, ["Returned", "Forwarded"])) == [False, True]
    assert selectors.history(actor, row.incident_id).count() == 2
    assert AuditEvent.objects.filter(action="privacy.incident_changed").count() == 1
