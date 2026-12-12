"""Synthetic connected-system calls through the actual versioned endpoints."""

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.history import read_history
from core.models import AuditEvent, LabModule, RecordRevision
from inbound import services
from inbound.models import Activity, Receipt, Scope, Window
from links.models import ExternalRecordLink, ExternalSystem
from nonconformance import capa_services
from nonconformance import services as quality
from nonconformance.models import (
    CapaEvidenceLink,
    CapaLink,
    ExternalLink,
    ExternalOrigin,
    Nonconformance,
)

pytestmark = pytest.mark.django_db

BASE = "/api/v1/nonconformances/"
ORIGIN = "https://lab.example.invalid"
SCOPES = (Scope.NC_OPEN, Scope.NC_READ, Scope.NC_LINK)
REFERENCE = {
    "record_type": "report",
    "identifier": "SYN-001",
    "url": "https://qm.example.invalid/report/1",
}
OPEN = {
    "title": "Printer calibration",
    "description": "A synthetic calibration report could not be printed.",
    "source": "equipment",
    "severity": "minor",
    "area": "Receiving",
    "raised_by": "Alex Example",
    "reference": REFERENCE,
}
EXTRA = {"record_type": "other", "identifier": "SYN-IMPACT-002"}


@pytest.fixture
def staff(settings):
    settings.PUBLIC_URL = ORIGIN
    LabModule.objects.create(key="nonconformance", is_enabled=True)
    admin = User.objects.create_user(username="nc-admin")
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    return admin


def connect(staff, name):
    system = ExternalSystem.objects.create(
        name=name, key=name, kind="openbga", base_url="https://qm.example.invalid"
    )
    return services.connect(actor=staff, system_id=system.pk)


def issue(staff, connection, scopes=SCOPES):
    _, value = services.issue_token(
        actor=staff,
        connection_id=connection.pk,
        scopes=scopes,
        expires_at=timezone.now() + timedelta(hours=1),
    )
    return Client(HTTP_AUTHORIZATION=f"Bearer {value}")


@pytest.fixture
def system(staff):
    return connect(staff, "qm")


@pytest.fixture
def api(staff, system):
    return issue(staff, system)


def post(api, body=OPEN, *, path=BASE, key="open-1"):
    return api.post(
        path, body, secure=True, content_type="application/json", HTTP_IDEMPOTENCY_KEY=key
    )


def read(api, nc):
    return api.get(f"{BASE}{nc.number}/", secure=True)


def add(api, nc, body=EXTRA, key="link-1"):
    return post(api, body, path=f"{BASE}{nc.number}/references/", key=key)


def unlink(staff, row):
    nc = Nonconformance.objects.get(pk=row.nonconformance_id)
    quality.unlink_record(
        actor=staff, nc=nc, expected_revision=nc.revision, external_link=row, reason="Duplicate"
    )


@pytest.fixture
def nc(api):
    assert post(api).status_code == 201
    return Nonconformance.objects.get()


def test_open_attribution_replay_and_immutable_origin(api, system, staff):
    response = post(api)
    assert response.status_code == 201
    nc = Nonconformance.objects.get()
    assert response.json() == {
        "number": nc.number,
        "status": "open",
        "url": ORIGIN + reverse("nonconformance:detail", args=[nc.pk]),
    }
    assert nc.owner_id is None and nc.raised_by == system.account
    origin = nc.external_origin
    assert origin.raised_by_name == OPEN["raised_by"]
    assert origin.reference == nc.external_links.get()
    assert origin.reference.link.system == system.system
    assert origin.reference.role == "involved"
    assert origin.reference.added_by == system.account
    token = system.tokens.get()
    receipt = Receipt.objects.get()
    assert receipt.response == response.json()
    assert receipt.activity.token == token and receipt.activity.nc_ids == [nc.pk]
    assert receipt.activity.request_ref == response["X-Request-ID"]
    changes = AuditEvent.objects.filter(request_ref=response["X-Request-ID"])
    assert set(changes.values_list("action", flat=True)) == {
        "nonconformance.raised",
        "nonconformance.record_linked",
        "external_link.created",
        "inbound.changed",
    }
    assert not changes.exclude(actor=system.account).exists()
    change = changes.get(action="inbound.changed")
    assert change.after["token_id"] == str(token.pk)
    assert change.after["system_id"] == system.system_id
    assert change.after["idempotency_key"] == "open-1"
    assert post(api, OPEN | {"title": "Wrong"}).status_code == 409
    assert post(api, key="").status_code == 400

    # A rotated token can replay the same operation. Neither staff-only changes nor a
    # change to the history become possible because the machine raised the record.
    replacement = issue(staff, system)
    assert post(replacement).json() == response.json()
    assert Nonconformance.objects.count() == Receipt.objects.count() == 1
    assert AuditEvent.objects.filter(action="nonconformance.raised").count() == 1
    with pytest.raises(PermissionDenied):
        quality.set_owner(actor=system.account, nc=nc, expected_revision=nc.revision, owner=staff)
    with pytest.raises(DatabaseError), transaction.atomic():
        ExternalOrigin.objects.update(raised_by_name="Other")
    with pytest.raises(DatabaseError), transaction.atomic():
        ExternalOrigin.objects.all().delete()


def test_history_tracks_the_system_and_links_once_without_external_values(api, staff, system, nc):
    origin = nc.external_origin.reference
    assert post(api).status_code == 201
    assert add(api, nc).status_code == add(api, nc).status_code == 201
    extra = nc.external_links.exclude(pk=origin.pk).get()
    unlink(staff, origin)

    with pytest.raises(PermissionDenied):
        read_history(system.account, "nc", nc.pk)
    report = read_history(staff, "nc", nc.pk)
    assert not report.incomplete
    opened, linked, removed = report.entries
    assert opened.actor == linked.actor == system.account.get_full_name()
    assert removed.actor == staff.username and removed.reason == "Duplicate"
    events = AuditEvent.objects.filter(object_type=nc._meta.label_lower, object_id=str(nc.pk))
    assert set(events.filter(pk__in=opened.event_ids).values_list("action", flat=True)) == {
        "nonconformance.raised",
        "nonconformance.record_linked",
    }
    event = events.get(pk__in=linked.event_ids)
    assert event.action == "nonconformance.record_linked"
    assert (
        linked.reason == event.reason == "The connected system identified another involved record."
    )
    comparison = {item.field: item for item in report.compare(1, 3)}
    original = comparison["Original external record ID"]
    assert original.before == original.after == str(origin.pk)
    added = comparison[f"External record {extra.pk} · Link ID"]
    assert added.before is None and added.after == str(extra.link_id)
    assert comparison[f"External record {origin.pk} · Removed by ID"].after == str(staff.pk)
    revisions = RecordRevision.objects.filter(family="nc", record_id=nc.pk)
    stored = list(revisions.values("baseline", "delta", "reason", "actor_name"))
    for value in (
        OPEN["raised_by"],
        REFERENCE["identifier"],
        REFERENCE["url"],
        EXTRA["identifier"],
    ):
        assert value not in str(stored) and value not in str(report)


def test_staff_link_to_a_connected_system_requires_its_own_reason(staff, system, nc):
    with pytest.raises(ValidationError, match="reason"):
        quality.link_record(
            actor=staff,
            nc=nc,
            expected_revision=nc.revision,
            system=system.system,
            role="involved",
            **EXTRA,
        )
    assert not ExternalRecordLink.objects.filter(identifier=EXTRA["identifier"]).exists()
    assert RecordRevision.objects.filter(family="nc", record_id=nc.pk).count() == 1


def test_failed_receipt_audit_rolls_back_reference_and_history(api, nc, monkeypatch):
    def refuse(**kwargs):
        raise DatabaseError("Failed to record the inbound activity.")

    monkeypatch.setattr("inbound.transport.record_event", refuse)
    with pytest.raises(DatabaseError, match="inbound activity"):
        add(api, nc)
    assert RecordRevision.objects.filter(family="nc", record_id=nc.pk).count() == 1
    assert not ExternalRecordLink.objects.filter(identifier=EXTRA["identifier"]).exists()
    assert nc.external_links.count() == Receipt.objects.count() == 1


def test_same_source_different_key_reuses_link_without_changing_it(api, nc):
    reference = REFERENCE | {"display_label": "Replacement", "url": "https://qm.example.invalid/2"}
    response = post(api, OPEN | {"reference": reference}, key="open-2")
    assert response.status_code == 201 and response.json()["number"] != nc.number
    link = ExternalRecordLink.objects.get()
    assert link.display_label == REFERENCE["identifier"] and link.url == REFERENCE["url"]
    assert link.nonconformance_links.count() == 2


def test_module_off_even_replays_and_bad_calls_leave_no_trace(api, nc):
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    before = AuditEvent.objects.count()
    assert post(api).status_code == read(api, nc).status_code == add(api, nc).status_code == 404
    assert post(Client(), {"unknown": "x"}, key="").status_code == 404
    assert AuditEvent.objects.count() == before
    assert Window.objects.get().calls == Activity.objects.count() == Receipt.objects.count() == 1
    assert ExternalLink.objects.count() == Nonconformance.objects.count() == 1


def test_tokens_cannot_borrow_scopes_from_each_other(staff, system, api, nc):
    reader = issue(staff, system, [Scope.NC_READ])
    assert post(reader).status_code == add(reader, nc).status_code == 403
    assert read(reader, nc).status_code == 200
    other = issue(staff, connect(staff, "second"), [Scope.NC_OPEN])
    assert read(other, nc).status_code == add(other, nc).status_code == 403
    assert ExternalLink.objects.count() == 1


def test_origin_survives_removal_but_other_system_must_still_have_a_link(staff, api, nc):
    second = connect(staff, "second")
    other = issue(staff, second)
    assert read(other, nc).status_code == add(other, nc).status_code == 404
    first = quality.link_record(
        actor=staff,
        nc=nc,
        expected_revision=nc.revision,
        role="reviewed",
        system=second.system,
        record_type="order",
        identifier="SYN-11",
        reason="The second system holds the reviewed order.",
    )
    assert read(other, nc).status_code == 200
    assert add(other, nc).status_code == 201
    assert add(other, nc).json() == {"number": nc.number}
    unlink(staff, first)
    assert read(other, nc).status_code == 200
    unlink(staff, ExternalLink.objects.get(link__identifier=EXTRA["identifier"]))
    assert read(other, nc).status_code == add(other, nc).status_code == 404
    assert add(other, nc, key="new-link").status_code == 404

    unlink(staff, nc.external_origin.reference)
    assert read(api, nc).status_code == 200
    assert post(api).status_code == 201
    assert add(api, nc).status_code == 201
    assert ExternalLink.objects.get(removed_at=None).added_by == nc.raised_by


def test_staff_record_has_no_source_and_only_active_references_grant_access(api, staff, system):
    record = quality.raise_nonconformance(
        actor=staff,
        title="Existing issue",
        description="Existing description",
        source="internal",
        severity="major",
    )
    assert not hasattr(record, "external_origin")
    assert read(api, record).status_code == add(api, record).status_code == 404
    row = quality.link_record(
        actor=staff,
        nc=record,
        expected_revision=record.revision,
        system=system.system,
        record_type="report",
        identifier="SYN-REPORT",
        reason="The report was reviewed during the investigation.",
        role="reviewed",
    )
    assert read(api, record).status_code == 200
    for invalid in (
        {"record_type": "patient"},
        {"system": "other"},
        {"patient_data": True},
        {"role": "reviewed"},
        {"url": "https://other.example.invalid/3"},
    ):
        assert add(api, record, EXTRA | invalid).status_code == 400
    assert record.external_links.count() == 1
    unlink(staff, row)
    assert read(api, record).status_code == add(api, record).status_code == 404


def test_invalid_input_rolls_back_nc_reference_and_events(api, staff, system):
    services.set_policy(
        actor=staff,
        connection_id=system.pk,
        expected_revision=system.revision,
        reason="Allow for tickets",
        allow_person_links=True,
    )
    before = AuditEvent.objects.count()
    for bad in (
        {"title": True},
        {"owner": 1},
        {"raised_by": "a" * 121},
        {"source": "unknown"},
        {"area": ""},
        {"severity": "high"},
        {"patient_data": "private"},
        {"reference": []},
        {"reference": EXTRA},
        *(
            {"reference": REFERENCE | change}
            for change in (
                {"system": 1},
                {"record_type": "patient"},
                {"record_type": "participant"},
                {"record_type": "donor"},
                {"url": "https://other.example.invalid/1"},
                {"patient": True},
                {"identifier": 42},
                {"role": "corrected"},
            )
        ),
    ):
        response = post(api, OPEN | bad)
        assert response.status_code == 400 and response.json() == {"error": "invalid_request"}
    assert AuditEvent.objects.count() == before
    assert not Nonconformance.objects.exists()
    assert not RecordRevision.objects.filter(family="nc").exists()
    assert not ExternalRecordLink.objects.exists()
    assert not Receipt.objects.exists()
    assert post(api).status_code == 201


def test_exact_read_fields_and_closed_record(staff, nc, api, settings):
    settings.TIME_ZONE = "America/New_York"
    fields = {
        "number": nc.number,
        "status": "open",
        "url": ORIGIN + reverse("nonconformance:detail", args=[nc.pk]),
        "impact": None,
        "effectiveness": None,
        "closed_on": None,
        "capas": [],
    }
    assert read(api, nc).json() == fields
    activity = Activity.objects.get(outcome="read")
    assert activity.scope == "nc.read" and activity.nc_ids == [nc.pk]
    assert api.get(f"{BASE}{nc.number}/?fields=description", secure=True).status_code == 400
    assert add(api, nc).status_code == 201
    owner = User.objects.create_user(username="nc-owner", email="owner@example.invalid")
    owner.groups.add(Group.objects.get_or_create(name="technical")[0])
    for impact in ("none", "affected", "not_applicable"):
        Nonconformance.objects.filter(pk=nc.pk).update(
            impact=impact,
            impact_recorded_by=staff,
            impact_assessment="Internal text",
            effectiveness="effective",
            effectiveness_checked_by=staff,
            owner=owner,
            status="closed",
            closed_at=datetime(2026, 12, 1, 1, tzinfo=UTC),
            closed_by=staff,
        )
        assert read(api, nc).json() == fields | {
            "status": "closed",
            "impact": impact,
            "effectiveness": "effective",
            "closed_on": "2026-11-30",
        }
    assert add(api, nc).status_code == 201
    assert add(api, nc, EXTRA | {"identifier": "more"}, "new").status_code == 400
    assert ExternalLink.objects.count() == 2


def test_origins_and_current_links_displayed_without_creating_evidence(staff, client, nc, api):
    capa = capa_services.open_from_nonconformance(
        actor=staff,
        nc=nc,
        expected_revision=nc.revision,
        title="Synthetic plan",
        problem="Internal CAPA description",
        reason="The printer failure calls for a corrective action plan.",
    )
    capa.refresh_from_db()
    revision = capa.revision
    nc.refresh_from_db()
    before = nc.revision
    assert add(api, nc).status_code == 201
    nc.refresh_from_db()
    assert nc.revision == before + 1
    assert read(api, nc).json()["capas"] == [{"number": capa.number, "status": capa.status}]
    capa.refresh_from_db()
    assert capa.revision == revision and not CapaEvidenceLink.objects.exists()
    client.force_login(staff)
    capa_url = reverse("nonconformance:capa-detail", args=[capa.pk])
    nc_url = reverse("nonconformance:detail", args=[nc.pk])
    assert EXTRA["identifier"] in client.get(capa_url).content.decode()
    unlink(staff, nc.external_origin.reference)
    page = client.get(nc_url).content.decode()
    assert OPEN["raised_by"] in page and REFERENCE["identifier"] in page
    assert "(link removed)" in page and "Original record" in page
    page = client.get(capa_url).content.decode()
    assert EXTRA["identifier"] in page and REFERENCE["identifier"] not in page
    capa_services.unlink_nonconformance(
        actor=staff,
        capa=capa,
        expected_revision=revision,
        link=CapaLink.objects.get(),
        reason="Separate project",
    )
    assert read(api, nc).json()["capas"] == []
    assert EXTRA["identifier"] not in client.get(capa_url).content.decode()


@pytest.mark.django_db(transaction=True)
def test_same_key_concurrently_across_tokens_creates_one_record(staff, system, api):
    clients = [api, issue(staff, system)]
    barrier = Barrier(2)

    def submit(client):
        try:
            barrier.wait(timeout=10)
            result = post(client)
            return result.status_code, result.json()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(submit, clients)
    assert first == second and first[0] == 201
    assert (
        ExternalLink.objects.count()
        == Receipt.objects.count()
        == Nonconformance.objects.count()
        == 1
    )
    assert sorted(Activity.objects.values_list("outcome", flat=True)) == ["changed", "replayed"]


@pytest.mark.django_db(transaction=True)
def test_last_reference_removed_while_a_request_waits(staff, nc):
    """The linked system is in scope at first lookup but no longer when it gets the lock."""
    second = connect(staff, "second")
    other = issue(staff, second)
    reference = quality.link_record(
        actor=staff,
        nc=nc,
        expected_revision=nc.revision,
        role="involved",
        system=second.system,
        record_type="order",
        identifier="SYN-12",
        reason="The order is involved in the incident.",
    )

    def submit():
        try:
            return add(other, nc)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            unlink(staff, reference)
            result = pool.submit(submit)
            with connection.cursor() as cursor:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    cursor.execute(
                        "SELECT 1 FROM pg_locks WHERE NOT granted "
                        "AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
                    )
                    if cursor.fetchone():
                        break
                    time.sleep(0.02)
                else:
                    pytest.fail("The link request did not wait for the removal")
        assert result.result(timeout=10).status_code == 404
    assert not ExternalRecordLink.objects.filter(identifier=EXTRA["identifier"]).exists()
    assert not Receipt.objects.filter(connection=second).exists()
