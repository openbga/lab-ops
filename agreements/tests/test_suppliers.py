"""Supplier evaluations and retention follow current organization-wide access."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.http import Http404

from accounts.models import User
from agreements import selectors, services, suppliers
from agreements.models import Approval, Kind, Outcome, Supplier
from agreements.supplier_history import FAMILY
from clients.models import ClientSite
from core import history
from core.models import AuditEvent, RecordRevision
from desk.models import ServiceRequest
from documents.services import laboratory_today
from locations.models import Region, RegionCountry
from nonconformance.tests.test_review_trends_round3_writers import (
    background,
    wait_for_database_lock,
)
from region_access.models import RegionGrant, RegionPolicy
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

REASON = "Dispatch changed its office hours."
RETIREMENT = "The service is no longer in use."
DETAILS = dict(name="Example Dispatch Partners", kind=Kind.SERVICE, service="Courier service")


def _edit(actor, supplier, **changes):
    details = dict(
        actor=actor,
        supplier=supplier,
        expected_revision=supplier.revision,
        reason=REASON,
        name=supplier.name,
        kind=supplier.kind,
        service=supplier.service,
        certificate_number=supplier.certificate_number,
        approval=supplier.approval,
        evaluated_on=supplier.evaluated_on,
        evaluation_note=supplier.evaluation_note,
    )
    return suppliers.edit(**(details | changes))


def _retire(actor, supplier, reason=RETIREMENT):
    return suppliers.retire(
        actor=actor, supplier=supplier, expected_revision=supplier.revision, reason=reason
    )


def test_evaluations_and_retirement_preserve_each_earlier_decision(supplier, lead, admin):
    assert supplier.number == f"SUP-{supplier.pk:06d}"
    assert supplier.created_by == lead and supplier.revision == 1
    assert supplier.approval == Approval.PENDING and supplier.evaluated_on is None
    today = laboratory_today()
    earlier = today - timedelta(days=1)
    supplier = _edit(
        admin,
        supplier,
        certificate_number="  001-A  ",
        approval=Approval.APPROVED,
        evaluated_on=earlier,
        evaluation_note="  Office hours confirmed.  ",
    )
    assert supplier.certificate_number == "001-A"
    supplier = _edit(
        lead,
        supplier,
        approval=Approval.SUSPENDED,
        evaluated_on=today,
        evaluation_note="Office closed.",
    )
    supplier = _retire(admin, supplier)
    assert supplier.retired_at and supplier.retired_by == admin
    assert supplier.retirement_reason == RETIREMENT
    assert selectors.suppliers(lead).get() == supplier
    report = history.read_history(lead, FAMILY, supplier.pk)
    assert not report.incomplete and not report.signatures
    assert history.owner_module(FAMILY) == selectors.MODULE
    assert len(report.revisions) == supplier.revision == 4
    assert [r.actor for r in report.revisions] == [lead.username, admin.username] * 2
    assert [r.reason for r in report.revisions] == ["", REASON, REASON, RETIREMENT]
    changes = report.compare(2, 3)
    assert history.Change("Approval", "Approved", "Suspended") in changes
    assert history.Change("Evaluated on", earlier.isoformat(), today.isoformat()) in changes
    assert (
        history.Change("Evaluation notes", "Office hours confirmed.", "Office closed.") in changes
    )

    events = AuditEvent.objects.filter(action__startswith="agreements.supplier_").order_by(
        "occurred_at"
    )
    assert [event.action for event in events] == [
        "agreements.supplier_created",
        "agreements.supplier_edited",
        "agreements.supplier_edited",
        "agreements.supplier_retired",
    ]
    for revision, event in enumerate(events, 1):
        assert event.object_id == str(supplier.pk) and not event.reason
        assert event.after == {"revision": revision}
        assert event.before == ({"revision": revision - 1} if revision > 1 else {})
    for change in (
        lambda: _edit(lead, supplier, name="New name"),
        lambda: _retire(admin, supplier),
    ):
        with pytest.raises(ValidationError, match="retired"):
            change()


@pytest.mark.parametrize(
    "invalid",
    [
        {"name": "  "},
        {"name": "x" * 161},
        {"service": " "},
        {"service": "x" * 1001},
        {"certificate_number": "x" * 101},
        {"evaluation_note": "x" * 2001},
        {"kind": "other"},
        {"approval": "other"},
        {"approval": Approval.APPROVED},
        {"approval": Approval.DECLINED},
        {"approval": Approval.SUSPENDED},
        {"evaluated_on": "2026-01-01"},
    ],
)
def test_invalid_supplier_writes_nothing(lead, invalid):
    with pytest.raises(ValidationError):
        suppliers.create(actor=lead, **(DETAILS | invalid))
    assert not Supplier.objects.exists()
    assert not AuditEvent.objects.filter(action__startswith="agreements.").exists()


def test_refused_edits_leave_original_details_and_history(supplier, lead):
    for changes in (
        {},
        {"reason": " ", "name": "New name"},
        {"expected_revision": True, "name": "New name"},
        {"expected_revision": 2, "name": "New name"},
        {"approval": Approval.APPROVED},
        {"evaluated_on": laboratory_today() + timedelta(days=1)},
    ):
        with pytest.raises(ValidationError):
            _edit(lead, supplier, **changes)
    with pytest.raises(ValidationError, match="reason"):
        _retire(lead, supplier, " ")
    with patch("agreements.suppliers.record_event", side_effect=RuntimeError("audit failed")):
        with pytest.raises(RuntimeError, match="audit failed"):
            _retire(lead, supplier)
    supplier.refresh_from_db()
    assert supplier.revision == 1 and not supplier.retired_at
    assert RecordRevision.objects.filter(family=FAMILY, record_id=supplier.pk).count() == 1


def test_only_active_human_supervisors_and_admins(supplier, make_user, organization, manager, tech):
    for actor in (
        manager,
        tech,
        make_user("agent", "client_services"),
        make_user("portal", "admin", client=organization),
        User.objects.create_user("automated", is_machine=True, is_active=False),
        make_user("former", "supervisor", is_active=False),
        make_user("owner", is_superuser=True),
    ):
        assert not selectors.can_manage_suppliers(actor)
        assert not selectors.suppliers(actor).exists()
        with pytest.raises(Http404):
            history.read_history(actor, FAMILY, supplier.pk)
        with pytest.raises(PermissionDenied):
            suppliers.create(actor=actor, **DETAILS)
        with pytest.raises(PermissionDenied):
            _edit(actor, supplier, kind=Kind.REFERRAL)
        with pytest.raises(PermissionDenied):
            _retire(actor, supplier)


@pytest.mark.parametrize("access", ["role", "region", "module"])
def test_pending_reads_and_changes_lose_access(supplier, lead, admin, module_on, access):
    rows = selectors.suppliers(lead)
    assert selectors.can_manage_suppliers(lead)
    if access == "role":
        lead.groups.clear()
    elif access == "region":
        RegionPolicy.objects.create(is_enabled=True)
        RegionGrant.objects.create(
            user=lead, region=Region.objects.create(name="North"), granted_by=admin
        )
        RegionGrant.objects.create(user=admin, region=None, granted_by=admin)
        assert selectors.suppliers(admin).get() == supplier
    else:
        module_on.is_enabled = False
        module_on.save(update_fields=["is_enabled"])
    assert not rows.exists()
    assert not selectors.can_manage_suppliers(lead)
    with pytest.raises(Http404):
        history.read_history(lead, FAMILY, supplier.pk)
    with pytest.raises(Http404 if access == "module" else PermissionDenied):
        _retire(lead, supplier)


def test_database_keeps_supplier_identity_history_and_retirement(supplier, admin):
    rows = Supplier.objects.filter(pk=supplier.pk)
    with pytest.raises(DatabaseError, match="Keep suppliers"), transaction.atomic():
        rows.delete()
    for changes in ({"created_by": admin, "revision": 2}, {"revision": 3}, {"name": "Changed"}):
        with pytest.raises(DatabaseError, match="registration"), transaction.atomic():
            rows.update(**changes)
    with pytest.raises(DatabaseError, match="supplier_evaluation"), transaction.atomic():
        rows.update(approval=Approval.APPROVED, revision=2)
    with pytest.raises(DatabaseError, match="Missing supplier"), transaction.atomic():
        rows.update(revision=2)
        connection.cursor().execute("SET CONSTRAINTS agreements_supplier_revision IMMEDIATE")
    _retire(admin, supplier)
    with pytest.raises(DatabaseError, match="retired suppliers"), transaction.atomic():
        rows.update(revision=3, retired_at=None, retired_by=None, retirement_reason="")


def test_migration_keeps_existing_records(supplier):
    with pytest.raises(IrreversibleError, match="Suppliers or agreements"), transaction.atomic():
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate([("agreements", None)])
    supplier.refresh_from_db()
    assert supplier.revision == 1


@pytest.mark.django_db(transaction=True)
def test_retirement_waits_for_evaluation_and_refuses_stale_revision(supplier, admin, lead):
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            _edit(lead, supplier, approval=Approval.DECLINED, evaluated_on=laboratory_today())
            pending, pid = background(pool, lambda: _retire(admin, supplier))
            wait_for_database_lock(pid)
        with pytest.raises(ValidationError, match="changed"):
            pending.result(timeout=15)
    supplier.refresh_from_db()
    assert not supplier.retired_at and supplier.approval == Approval.DECLINED
    assert supplier.revision == 2


@pytest.fixture
def client_agreement(manager, organization, lead, pdf):
    return services.create(
        actor=manager,
        client=organization,
        expected_revision=organization.revision,
        title="Client contact agreement",
        starts_on=laboratory_today(),
        reviewer=lead,
        review_due_on=laboratory_today() + timedelta(days=1),
        files=[pdf],
    )


def test_directory_choices_and_assigned_agreements_follow_active_sites_and_tickets(
    client_agreement, organization, lead, manager, tech
):
    region = Region.objects.create(name="North")
    RegionCountry.objects.create(region=region, country="CA")
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(user=manager, region=None, granted_by=manager)
    RegionGrant.objects.create(user=lead, region=region, granted_by=manager)
    choices = selectors.people(manager, organization).filter(pk=lead.pk)
    assert not choices.exists() and not selectors.agreements(lead).exists()
    site = ClientSite.objects.create(client=organization, name="Dispatch office", country="CA")
    assert choices.exists() and selectors.agreements(lead).get() == client_agreement
    site.is_active = False
    site.save(update_fields=["is_active"])
    assert not choices.exists() and not selectors.agreements(lead).exists()

    category = RequestCategory.objects.create(key="dispatch", name="Dispatch", is_restricted=True)
    ServiceRequest.objects.create(
        team=Team.objects.create(name="Dispatch", slug="dispatch"),
        category=category,
        region=region,
        client=organization,
        subject="Contact details",
        channel="phone",
        created_by=manager,
    )
    lead.groups.add(tech.groups.get())
    pending = selectors.agreements(lead)
    assert choices.exists() and pending.get() == client_agreement
    lead.groups.remove(lead.groups.get(name="supervisor"))
    assert not choices.exists() and not pending.exists()
    assert not selectors.agreements(lead).exists()
    category.is_restricted = False
    category.save(update_fields=["is_restricted"])
    assert choices.exists() and selectors.agreements(lead).get() == client_agreement


def test_database_refuses_late_files_or_reviews_after_revision_saved(client_agreement, lead):
    item = client_agreement.files.defer(None).get()
    with pytest.raises(DatabaseError, match="open agreement revision"), transaction.atomic():
        client_agreement.reviews.create(
            file=item,
            reviewed_by=lead,
            reviewed_on=laboratory_today(),
            outcome=Outcome.ACCEPTED,
            note="Contact confirmed.",
            next_due_on=client_agreement.review_due_on,
        )
    with pytest.raises(DatabaseError, match="open agreement revision"), transaction.atomic():
        item.pk = None
        item.save(force_insert=True)
    assert client_agreement.files.count() == 1 and not client_agreement.reviews.exists()
