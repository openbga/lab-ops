"""Synthetic records covering attachment ownership, earlier uploads and restricted access."""

from datetime import date

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from agreements import services as agreements
from attachments.inspection import inspect_bytes
from attachments.scan_sources import BYTE_PATHS
from attachments.services import create_request_with_files, withdraw_attachment
from core.models import LabModule
from desk.models import Status
from desk.services import change_status
from desk.tests import conftest as desk
from region_access.models import RegionGrant, RegionPolicy
from retention import workspace
from retention.catalog import sources_for, target
from retention.services import change_hold
from ticket_mail import policy, review
from ticket_mail.models import HeldFile, HeldMessage, Receipt
from training.personnel import services as personnel

pytestmark = pytest.mark.django_db

category = desk.category
group = desk.group
clinic = desk.clinic
make_user = desk.make_user


@pytest.fixture
def admin(make_user):
    return make_user("records", "admin")


@pytest.fixture
def upload():
    return inspect_bytes("private-name.txt", b"Synthetic note")


@pytest.fixture
def ticket(admin, category, clinic, upload):
    return create_request_with_files(
        actor=admin,
        category=category,
        client=clinic,
        subject="Synthetic private title",
        first_entry_kind="note",
        first_entry_body="Synthetic note",
        channel="email",
        files=[upload],
    )


def grant_patient_access(admin):
    admin.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )


@pytest.fixture
def mailbox(admin, category, monkeypatch):
    # Exercise the real switch and review gate without configuring any mail transport.
    monkeypatch.setattr(policy, "available", lambda: True)
    grant_patient_access(admin)
    return policy.save(
        actor=admin,
        enabled=True,
        category=category,
        text_categories=[],
        expected_revision=0,
        reason="Test the review queue.",
    )


def test_all_retained_types_use_metadata_queries(admin, mailbox, ticket):
    for module in (
        "agreements",
        "training",
        "nonconformance",
        "internal_audits",
        "documents",
        "labeval",
    ):
        LabModule.objects.update_or_create(key=module, defaults={"is_enabled": True})
    found = []
    for source in sources_for(admin, "files"):
        rows = source.records(admin)
        found.append(rows.model._meta.label_lower)
        # Exercise each SELECT, including related dates and links, even with empty tables.
        list(rows[:1])
        selected = str(rows.query).split(" FROM ", 1)[0]
        for field in ("original_name", "data", "image", "content", "filename", "description"):
            assert f'."{field}"' not in selected
    assert sorted(found) == sorted(BYTE_PATHS)
    results = workspace.review(admin, category="files", mode="all")
    assert [(item.source.key, item.record_id) for item in results.page] == [
        ("ticket-files", str(ticket.attachments.get().pk))
    ]


def test_ticket_and_withdrawn_file_have_separate_dates_and_holds(admin, ticket):
    file = ticket.attachments.get()
    withdraw_attachment(actor=admin, attachment_id=file.pk, reason="Incorrect example.")
    source, row = target(admin, "ticket-files", file.pk)
    assert row.retained_on == timezone.localdate(file.uploaded_at)
    assert source.reference(row) == f"Ticket file {file.pk}"
    assert source.href(row) == reverse("desk:request-detail", args=[ticket.pk])
    assert "original_name" in row.get_deferred_fields()
    ticket.refresh_from_db()
    ticket = change_status(
        actor=admin,
        request=ticket,
        expected_revision=ticket.revision,
        status=Status.RESOLVED,
        summary="Example complete.",
    )
    source, row = target(admin, "tickets", ticket.pk)
    assert source.reference(row) == ticket.number
    assert "subject" in row.get_deferred_fields()
    assert row.retained_on is None
    for kind, pk in (("tickets", ticket.pk), ("ticket-files", file.pk)):
        decision = change_hold(
            actor=admin,
            source=kind,
            record_id=str(pk),
            held=True,
            expected_revision=0,
            reason="Keep the example.",
        )
        assert decision.held
    ticket = change_status(
        actor=admin, request=ticket, expected_revision=ticket.revision, status=Status.CLOSED
    )
    assert target(admin, "tickets", ticket.pk)[1].retained_on == timezone.localdate(
        ticket.closed_at
    )


def test_ticket_and_file_require_current_grant_and_region(admin, ticket, category):
    file = ticket.attachments.get()
    category.preset = "privacy"
    category.save(update_fields=["preset"])
    targets = (("tickets", ticket.pk), ("ticket-files", file.pk))
    for key, pk in targets:
        with pytest.raises(Http404):
            target(admin, key, pk, lock=True)
    assert not workspace.review(admin, mode="all", q=ticket.number).page.paginator.count
    assert not workspace.review(
        admin, category="files", mode="all", q=str(file.pk)
    ).page.paginator.count
    grant_patient_access(admin)
    assert workspace.review(admin, mode="all", q=ticket.number).page.paginator.count == 1
    assert (
        workspace.review(admin, category="files", mode="all", q=str(file.pk)).page.paginator.count
        == 1
    )
    for key, pk in targets:
        assert target(admin, key, pk)[1].pk == pk
    RegionPolicy.objects.create(is_enabled=True)
    for key, pk in targets:
        with pytest.raises(Http404):
            target(admin, key, pk)


def test_agreement_files_follow_current_directory_access(admin, clinic, upload):
    LabModule.objects.create(key="agreements", is_enabled=True)
    agreement = agreements.create(
        actor=admin,
        client=clinic,
        expected_revision=clinic.revision,
        reviewer=admin,
        starts_on=date(2026, 1, 1),
        review_due_on=date(2026, 3, 1),
        title="Synthetic agreement",
        files=[upload],
    )
    file = agreement.files.get()
    source, row = target(admin, "agreement-files", file.pk, lock=True)
    assert source.href(row) == reverse("agreements:detail", args=[agreement.pk])
    assert "data" in row.get_deferred_fields()
    RegionPolicy.objects.create(is_enabled=True)
    with pytest.raises(Http404):
        target(admin, "agreement-files", file.pk)


def test_earlier_credential_evidence_is_still_in_scope(admin, make_user, upload):
    module = LabModule.objects.create(key="training", is_enabled=True)
    person = make_user("example-account", "client_services")
    details = dict(
        kind="other",
        name="Synthetic credential",
        issuer="Example issuer",
        issued_on=date(2026, 1, 1),
    )
    credential = personnel.add_credential(actor=admin, person=person, files=[upload], **details)
    earlier = credential.evidence_id
    personnel.update_credential(
        actor=admin,
        credential=credential,
        expected_revision=credential.revision,
        identifier="",
        valid_until=None,
        remove_file=True,
        reason="New evidence pending.",
        **details,
    )
    source, row = target(admin, "credential-files", earlier, lock=True)
    assert source.href(row) == reverse("training:personnel:detail", args=[person.pk, credential.pk])
    assert source.reference(row) == f"Credential file {earlier}"
    assert "data" in row.get_deferred_fields()
    module.is_enabled = False
    module.save(update_fields=["is_enabled"])
    with pytest.raises(Http404):
        target(admin, source.key, earlier)


def test_mail_attachment_only_during_authorized_review(admin, mailbox, make_user):
    receipt = Receipt.objects.create(fingerprint="a" * 64, outcome="held")
    message = HeldMessage.objects.create(receipt=receipt, verified=False)
    file = HeldFile.objects.create(message=message, name="private-name.txt", content=b"Example")
    other = make_user("other-admin", "admin")
    with pytest.raises(Http404):
        target(other, "mail-files", file.pk)
    source, row = target(admin, "mail-files", file.pk, lock=True)
    assert {"name", "content"}.issubset(row.get_deferred_fields())
    assert row.retained_on == timezone.localdate(receipt.received_at)
    assert source.href(row) == reverse("ticket_mail:review", args=[message.pk])
    review.decide(actor=admin, pk=message.pk, release=False, reason="Synthetic message.")
    with pytest.raises(Http404):
        target(admin, "mail-files", file.pk)


def test_decided_mail_only_exposes_an_existing_hold_until_release(
    admin, mailbox, make_user, monkeypatch
):
    receipt = Receipt.objects.create(fingerprint="b" * 64, outcome="held")
    message = HeldMessage.objects.create(
        receipt=receipt, verified=False, subject="Example subject", body="Synthetic private text"
    )
    file = HeldFile.objects.create(message=message, name="private-name.txt", content=b"Example")
    sibling = HeldFile.objects.create(message=message, name="other.txt", content=b"Other")
    identity = {"source": "mail-files", "record_id": str(file.pk)}
    change_hold(actor=admin, **identity, held=True, expected_revision=0, reason="Pending review.")
    review.decide(actor=admin, pk=message.pk, release=False, reason="Synthetic decision.")

    with pytest.raises(HeldMessage.DoesNotExist):
        review.read(actor=admin, pk=message.pk)
    with pytest.raises(Http404):
        target(admin, "mail-files", sibling.pk)
    _, row = target(admin, **identity)
    assert {"message_id", "name", "content"}.issubset(row.get_deferred_fields())
    assert row.pending_id is None
    results = workspace.review(admin, category="files", source="mail-files", mode="held")
    (item,) = results.page
    assert item.reference == f"Held email file {file.pk}"
    assert item.held and item.href is None
    assert item.retained_on == timezone.localdate(receipt.received_at)

    release = dict(**identity, held=False, expected_revision=1, reason="Review complete.")
    other = make_user("other-admin", "admin")
    with pytest.raises(Http404):
        change_hold(actor=other, **release)
    supervisor = make_user("mail-reviewer", "supervisor")
    grant_patient_access(supervisor)
    with pytest.raises(PermissionDenied):
        change_hold(actor=supervisor, **release)
    RegionPolicy.objects.create(is_enabled=True)
    with pytest.raises(Http404):
        change_hold(actor=admin, **release)
    RegionGrant.objects.create(user=admin, region=None, granted_by=admin)
    with monkeypatch.context() as disabled:
        disabled.setattr(policy, "available", lambda: False)
        with pytest.raises(Http404):
            change_hold(actor=admin, **release)
    change_hold(actor=admin, **release)
    assert not workspace.review(
        admin, category="files", source="mail-files", mode="all"
    ).page.paginator.count
    with pytest.raises(Http404):
        change_hold(actor=admin, **identity, held=True, expected_revision=2, reason="New review.")
