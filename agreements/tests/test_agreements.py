"""The same access and revision apply to an agreement, its reviews and all file versions."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from agreements import evidence, selectors, services, suppliers
from agreements.history import FAMILY
from agreements.models import Agreement, AgreementFile, Outcome, Review
from attachments import scan_job
from attachments.inspection import inspect_bytes
from attachments.models import ScanRequest
from clients.models import Client
from core import history
from core.models import AuditEvent, RecordRevision
from documents.services import laboratory_today
from locations.models import Region, RegionCountry
from nonconformance.tests.test_review_trends_round3_writers import (
    background,
    wait_for_database_lock,
)
from region_access.models import RegionGrant, RegionPolicy

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

START = date(2026, 1, 12)
DUE = date(2026, 2, 12)
NOTE = "Dispatch requested a different contact."
REASON = "The dispatch office moved."
DOWNLOAD = "agreements.file_downloaded"


@pytest.fixture
def terms(manager, organization, tech, pdf):
    return dict(
        actor=manager,
        client=organization,
        expected_revision=organization.revision,
        title="Client contact agreement",
        starts_on=START,
        reviewer=tech,
        review_due_on=DUE,
        files=[pdf],
    )


@pytest.fixture
def agreement(terms):
    return services.create(**terms)


@pytest.fixture
def replacement():
    return inspect_bytes("dispatch-contact.txt", b"Updated office contact")


def _change(actor, record):
    return dict(actor=actor, agreement=record, expected_revision=record.revision)


def _edit(actor, record, **changes):
    original = dict(
        title=record.title,
        starts_on=record.starts_on,
        ends_on=record.ends_on,
        reviewer=record.reviewer,
        review_due_on=record.review_due_on,
        reason=REASON,
    )
    return services.edit(**(_change(actor, record) | original | changes))


def _review(actor, record, **changes):
    review = dict(reviewed_on=START, outcome=Outcome.CHANGES, note=NOTE)
    return services.review(**(_change(actor, record) | review | changes))


def _download(actor, record, item):
    return evidence.download(actor=actor, agreement_id=record.pk, file_id=item.pk)


def test_reviews_pin_the_file_and_keep_earlier_outcomes(
    agreement, tech, manager, admin, replacement
):
    first = agreement.files.get()
    agreement = _review(tech, agreement, next_due_on=DUE)
    agreement = _edit(manager, agreement, files=[replacement])
    second = agreement.files.latest("pk")
    agreement = _review(tech, agreement, outcome=Outcome.END, note="Office closed.")
    assert agreement.review_due_on is None and not agreement.ended_at
    agreement = _review(tech, agreement, outcome=Outcome.ACCEPTED, note="Office reopened.")
    agreement = services.end(**_change(admin, agreement), reason=REASON)
    assert agreement.ended_at and agreement.ended_by == admin and agreement.end_reason == REASON
    assert list(agreement.reviews.order_by("pk").values_list("file", "outcome", "reviewed_by")) == [
        (first.pk, Outcome.CHANGES, tech.pk),
        (second.pk, Outcome.END, tech.pk),
        (second.pk, Outcome.ACCEPTED, tech.pk),
    ]
    report = history.read_history(tech, FAMILY, agreement.pk)
    assert not report.incomplete and len(report.revisions) == agreement.revision == 6
    assert report.revisions[1].actor == tech.username
    assert report.revisions[2].reason == report.revisions[-1].reason == REASON
    assert history.Change("Review 1 · Note", None, NOTE) in report.compare(1, 2)
    assert history.Change("File SHA-256", first.sha256, second.sha256) in report.compare(2, 3)
    assert history.Change("Review 2 · File ID", None, str(second.pk)) in report.compare(3, 4)
    events = AuditEvent.objects.filter(action__startswith="agreements.agreement_")
    assert events.count() == agreement.revision
    for event in events:
        assert not event.reason and set(event.after) == {"revision"}
        assert set(event.before) <= {"revision"}
    for action in (
        lambda: _edit(manager, agreement, title="Another title"),
        lambda: _review(tech, agreement),
        lambda: services.end(**_change(manager, agreement), reason=REASON),
    ):
        with pytest.raises(ValidationError, match="ended"):
            action()


def test_inspected_files_are_rechecked_versioned_and_audited(
    agreement, pdf, replacement, manager, tech
):
    first = agreement.files.get()
    assert "data" in first.get_deferred_fields()
    forged = replace(replacement, size=1, sha256=first.sha256, content_type="text/html")
    agreement = _edit(manager, agreement, files=[forged])
    second = agreement.files.latest("pk")
    assert second.uploaded_by == manager and second.pk != first.pk
    agreement = services.end(**_change(manager, agreement), reason=REASON)
    for item, upload in ((first, pdf), (second, replacement)):
        response = _download(tech, agreement, item)
        assert response.content == upload.data
        assert response["Content-Type"] == upload.content_type
        assert response["Cache-Control"] == "private, no-store"
        assert response["Content-Disposition"] == (
            f'attachment; filename="agreement-{agreement.pk}-file-{item.pk}.{upload.extension}"'
        )
        event = AuditEvent.objects.get(
            action=DOWNLOAD,
            actor=tech,
            object_type="agreements.agreementfile",
            object_id=str(item.pk),
        )
        assert not (event.before or event.after or event.reason)
    audit = str(list(AuditEvent.objects.values()))
    revisions = str(list(RecordRevision.objects.values()))
    assert replacement.name not in audit + revisions
    assert replacement.data.decode() not in audit + revisions
    assert REASON not in audit and agreement.title not in audit


def test_scans_apply_to_current_files_and_pinned_reviews(
    client, terms, manager, tech, replacement, settings, monkeypatch
):
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    original = inspect_bytes("terms.txt", b"First edition")
    record = services.create(**(terms | {"files": [original]}))
    first = reverse("agreements:download", args=[record.pk, record.files.get().pk])
    detail = reverse("agreements:detail", args=[record.pk])
    client.force_login(tech)
    for page in (detail, reverse("agreements:review", args=[record.pk])):
        text = client.get(page).content.decode()
        assert "Awaiting scan" in text and first not in text
    assert client.get(first).status_code == 403
    record = _review(tech, record)
    record = _edit(manager, record, files=[replacement])
    current = reverse("agreements:download", args=[record.pk, record.files.first().pk])
    assert ScanRequest.objects.filter(source="agreements.agreementfile").count() == 2
    monkeypatch.setattr("attachments.clamd.scan", lambda data: data == replacement.data)
    scan_job.run(timezone.now())
    text = client.get(detail).content.decode()
    assert "The scanner detected a threat." in text and first not in text
    assert "Scanned (clean)" in text and current in text
    assert client.get(first).status_code == 403
    assert not AuditEvent.objects.filter(action=DOWNLOAD).exists()
    assert client.get(current).content == replacement.data


def test_no_download_for_a_mismatched_record_failed_audit_or_digest(agreement, terms, tech):
    item = agreement.files.get()
    other = services.create(**terms)
    with pytest.raises(Http404):
        _download(tech, other, item)
    with patch("attachments.scanning.sha256") as digest:
        digest.return_value.hexdigest.return_value = "0" * 64
        with pytest.raises(Http404):
            _download(tech, agreement, item)
    with patch("agreements.evidence.record_event", side_effect=RuntimeError("audit failed")):
        with pytest.raises(RuntimeError, match="audit failed"):
            _download(tech, agreement, item)
    assert not AuditEvent.objects.filter(action=DOWNLOAD).exists()


def test_only_current_reviewer_records_outcomes_and_managers_edit(
    agreement, manager, admin, tech, lead
):
    for actor in (manager, admin):
        agreement.reviewer = actor
        with pytest.raises(PermissionDenied):
            _review(actor, agreement)
    agreement.refresh_from_db()
    with pytest.raises(PermissionDenied):
        _edit(tech, agreement, title="New title")
    with pytest.raises(PermissionDenied):
        services.end(**_change(tech, agreement), reason=REASON)
    with pytest.raises(Http404):
        _review(lead, agreement)
    assert agreement.revision == 1 and not agreement.reviews.exists()


def test_inactive_client_allows_reassignment_but_no_new_agreement(
    agreement, terms, manager, tech, lead, client
):
    item = agreement.files.get()
    Client.objects.filter(pk=agreement.client_id).update(is_active=False)
    with pytest.raises(ValidationError, match="active"):
        services.create(**terms)
    agreement = _review(tech, agreement)
    client.force_login(tech)
    args = [FAMILY, agreement.pk]
    csv = reverse("record_history:csv", args=args)
    assert NOTE.encode() in b"".join(client.post(csv).streaming_content)
    old_scope = selectors.agreements(tech)
    agreement = _edit(manager, agreement, reviewer=lead)
    assert not old_scope.exists()
    assert client.get(reverse("record_history:detail", args=args)).status_code == 404
    for route in ("csv", "print"):
        assert client.post(reverse(f"record_history:{route}", args=args)).status_code == 404
    with pytest.raises(Http404):
        _download(tech, agreement, item)
    with pytest.raises(Http404):
        _review(tech, agreement)
    assert _download(lead, agreement, item).status_code == 200
    assert _review(lead, agreement).revision == 4


def test_supplier_records_are_separate_and_retirement_keeps_existing_agreements(
    lead, supplier, pdf, tech, manager, admin
):
    args = dict(
        actor=lead,
        supplier=supplier,
        expected_revision=supplier.revision,
        title="Courier service terms",
        starts_on=START,
        ends_on=START,
        files=[pdf],
    )
    for changes in ({"reviewer": tech}, {"review_due_on": DUE}):
        with pytest.raises(ValidationError):
            services.create(**(args | changes))
    agreement = services.create(**args)
    item = agreement.files.get()
    with pytest.raises(PermissionDenied):
        _review(admin, agreement)
    for actor in (manager, tech):
        with pytest.raises((Http404, PermissionDenied)):
            services.create(**(args | {"actor": actor}))
        with pytest.raises(Http404):
            _download(actor, agreement, item)
        with pytest.raises(Http404):
            history.read_history(actor, FAMILY, agreement.pk)
    retired = suppliers.retire(
        actor=lead, supplier=supplier, expected_revision=supplier.revision, reason=REASON
    )
    with pytest.raises(ValidationError, match="retired"):
        services.create(**(args | {"expected_revision": retired.revision}))
    agreement = _edit(lead, agreement, ends_on=DUE)
    assert _download(admin, agreement, item).content == pdf.data
    assert services.end(**_change(lead, agreement), reason=REASON).ended_by == lead


def test_current_manager_role_and_assignment_control_old_versions(
    agreement, manager, tech, replacement, make_user
):
    first = agreement.files.get()
    alternate = make_user("dispatch", "client_services")
    changed = _edit(alternate, agreement, files=[replacement], reviewer=alternate)
    assert _review(alternate, changed).revision == 3
    assert _download(alternate, changed, first).status_code == 200
    old_scope = selectors.agreements(manager)
    manager.groups.set(tech.groups.all())
    assert not old_scope.exists()
    for actor in (manager, tech):
        with pytest.raises(Http404):
            _download(actor, changed, first)
        with pytest.raises(Http404):
            history.read_history(actor, FAMILY, changed.pk)


def test_ineligible_accounts_and_audit_access_cannot_read_or_assign(
    agreement, terms, make_user, organization
):
    auditor = make_user("auditor", "technical")
    auditor.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="review_audit_records")
    )
    item = agreement.files.get()
    people = [
        make_user("portal", "admin", client=organization),
        make_user("other", "admin", client=Client.objects.create(name="Another office")),
        User.objects.create_user("automated", is_machine=True, is_active=False),
        make_user("inactive", "account_manager", is_active=False),
        make_user("owner", is_superuser=True),
    ]
    for actor in people:
        with pytest.raises(ValidationError, match="reviewer"):
            services.create(**(terms | {"reviewer": actor}))
    for actor in [*people, auditor]:
        with pytest.raises(PermissionDenied):
            services.create(**(terms | {"actor": actor}))
        with pytest.raises((Http404, PermissionDenied)):
            _download(actor, agreement, item)
        with pytest.raises((Http404, PermissionDenied)):
            history.read_history(actor, FAMILY, agreement.pk)


def test_region_access_and_switch_checked_on_each_read_and_write(
    agreement, tech, manager, organization, terms, module_on
):
    region = Region.objects.create(name="North")
    RegionCountry.objects.create(region=region, country="CA")
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(user=manager, region=None, granted_by=manager)
    RegionGrant.objects.create(user=tech, region=region, granted_by=manager)
    Client.objects.filter(pk=organization.pk).update(country="CA")
    item = agreement.files.get()
    assert _download(tech, agreement, item).status_code == 200
    for disabled in (False, True):
        scope = selectors.agreements(tech)
        if disabled:
            module_on.is_enabled = False
            module_on.save(update_fields=["is_enabled"])
        else:
            Client.objects.filter(pk=organization.pk).update(country="US")
            with pytest.raises(ValidationError, match="reviewer"):
                services.create(**terms)
        assert not scope.exists()
        with pytest.raises(Http404):
            _download(tech, agreement, item)
        with pytest.raises(Http404):
            history.read_history(tech, FAMILY, agreement.pk)
        with pytest.raises(Http404):
            _review(tech, agreement)
        Client.objects.filter(pk=organization.pk).update(country="CA")


def test_invalid_terms_or_file_cannot_create_an_agreement(terms, pdf, supplier):
    for changes in (
        {"expected_revision": True},
        {"expected_revision": terms["expected_revision"] + 1},
        {"client": None},
        {"supplier": supplier},
        {"starts_on": "2026-01-01"},
        {"ends_on": START - timedelta(days=1)},
        {"title": " "},
        {"title": "x" * 161},
        {"reviewer": None},
        {"review_due_on": None},
        {"files": []},
        {"files": [pdf, pdf]},
        {"files": [replace(pdf, data=b"not a PDF")]},
    ):
        with pytest.raises(ValidationError):
            services.create(**(terms | changes))
    assert not Agreement.objects.exists()
    assert not AgreementFile.objects.exists()
    assert not AuditEvent.objects.filter(action="agreements.agreement_created").exists()


def test_refused_edits_and_reviews_leave_no_revisions(agreement, pdf, manager, tech):
    for changes in (
        {"files": [replace(pdf, name="another.pdf", sha256="0" * 64)]},
        {"title": "Changed", "reason": " "},
        {"review_due_on": None},
        {"reviewer": None},
        {"expected_revision": True, "ends_on": DUE},
    ):
        with pytest.raises(ValidationError):
            _edit(manager, agreement, **changes)
    for changes in (
        {"reviewed_on": laboratory_today() + timedelta(days=1)},
        {"next_due_on": START},
        {"outcome": "closed"},
        {"note": " "},
        {"note": "x" * 2001},
    ):
        with pytest.raises(ValidationError):
            _review(tech, agreement, **changes)
    with pytest.raises(ValidationError):
        services.end(**_change(manager, agreement), reason=" ")
    assert agreement.files.count() == 1 and not agreement.reviews.exists()
    assert RecordRevision.objects.filter(family=FAMILY).count() == 1


def test_failed_audit_rolls_back_file_and_review(agreement, manager, tech, replacement):
    with patch("agreements.services.record_event", return_value=None):
        with pytest.raises(RuntimeError, match="No change event"):
            _edit(manager, agreement, files=[replacement])
        with pytest.raises(RuntimeError, match="No change event"):
            _review(tech, agreement)
    agreement.refresh_from_db()
    assert agreement.revision == 1 and agreement.review_due_on == DUE
    assert agreement.files.count() == 1 and not agreement.reviews.exists()
    assert RecordRevision.objects.filter(family=FAMILY).count() == 1


def test_database_keeps_party_and_requires_current_file_and_history(
    agreement, manager, tech, replacement
):
    rows = Agreement.objects.filter(pk=agreement.pk)
    other = Client.objects.create(name="Another office")
    first = agreement.files.get()
    agreement = _edit(manager, agreement, files=[replacement])
    with pytest.raises(DatabaseError, match="original party"), transaction.atomic():
        rows.update(client=other, revision=3)
    with pytest.raises(DatabaseError, match="current file"), transaction.atomic():
        rows.update(revision=3)
        Review.objects.create(
            agreement=agreement,
            file=first,
            reviewed_on=START,
            reviewed_by=tech,
            outcome=Outcome.ACCEPTED,
            note=NOTE,
            next_due_on=DUE,
        )
    with pytest.raises(DatabaseError, match="Missing supplier"), transaction.atomic():
        rows.update(revision=3)
        connection.cursor().execute("SET CONSTRAINTS agreements_agreement_revision IMMEDIATE")


def test_existing_files_and_reviews_are_immutable(agreement, tech):
    agreement = _review(tech, agreement)
    for model, update in [(Review, {"note": REASON}), (AgreementFile, {"sha256": "f" * 64})]:
        with pytest.raises(DatabaseError), transaction.atomic():
            model.objects.filter(agreement=agreement).update(**update)
    with pytest.raises(DatabaseError), transaction.atomic():
        agreement.reviews.all().delete()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["history", "download"])
def test_reassignment_revokes_reads_waiting_on_the_lock(agreement, manager, tech, lead, operation):
    item = agreement.files.get()

    def read():
        if operation == "download":
            return _download(tech, agreement, item)
        return history.read_history(tech, FAMILY, agreement.pk)

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            _edit(manager, agreement, reviewer=lead)
            pending, pid = background(pool, read)
            wait_for_database_lock(pid)
        with pytest.raises(Http404):
            pending.result(timeout=15)
    assert not AuditEvent.objects.filter(action=DOWNLOAD).exists()


@pytest.mark.django_db(transaction=True)
def test_review_cannot_accept_a_replacement_file_the_reviewer_did_not_see(
    agreement, manager, tech, replacement
):
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            _edit(manager, agreement, files=[replacement])
            pending, pid = background(
                pool, lambda: _review(tech, agreement, outcome=Outcome.ACCEPTED)
            )
            wait_for_database_lock(pid)
        with pytest.raises(ValidationError, match="changed"):
            pending.result(timeout=15)
    agreement.refresh_from_db()
    assert agreement.revision == 2 and agreement.files.count() == 2
    assert not agreement.reviews.exists()
