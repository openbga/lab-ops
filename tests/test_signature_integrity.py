"""Signature checks across module, snapshot and region boundaries. Synthetic records only."""

import io
from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse
from django.utils import timezone

from audit_review import access_reviews, reviews
from audit_review.models import AccessReview, AccessReviewItem, Review
from core import signature_integrity as integrity
from core import signoffs
from core.models import LabModule, SignOff
from jobs import runner
from jobs.models import JobOutcome, SignatureCheckState
from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db


@pytest.fixture
def signer(staff):
    return staff("reviewer", "supervisor")


@pytest.fixture
def admin(staff):
    return staff("integrity_admin", "admin")


def _malformed(signer, *, content="[]"):
    # Append an invalid snapshot as test data. No stored history or trigger is changed.
    return SignOff.objects.create(
        signed_by=signer,
        record_type="nonconformance.nonconformance",
        record_id=7,
        meaning=SignOff.Meaning.APPROVED,
        signer_name="Synthetic reviewer",
        signer_username=signer.username,
        signed_at=timezone.now(),
        content=content,
        checksum=signoffs.checksum_of(content),
    )


def _good(signer, **kwargs):
    return signoffs.sign(
        signer=signer,
        record_type="nonconformance.nonconformance",
        record_id=8,
        facts={"number": "NC-000008", "findings": "Synthetic decision."},
        meaning=SignOff.Meaning.REVIEWED,
        **kwargs,
    )


def _legacy_reviews(signer, *, change_access_item=False):
    now = timezone.now()
    audit = Review(
        number="AR-900001",
        period_from=timezone.localdate() - timedelta(days=8),
        period_to=timezone.localdate() - timedelta(days=1),
        examined=["changes"],
        outcome=Review.Outcome.NOTHING,
        signed_by=signer,
        signer_name="Synthetic reviewer",
        signer_username=signer.username,
        signed_at=now,
    )
    audit.checksum = reviews.checksum(audit)
    audit.save()
    access = AccessReview(
        number="ACR-900001",
        scope=AccessReview.Scope.STAFF,
        accounts=1,
        grants=2,
        removals=0,
        signed_by=signer,
        signer_name="Synthetic reviewer",
        signer_username=signer.username,
        signed_at=now,
    )
    items = [
        AccessReviewItem(
            position=position,
            account=signer,
            account_name="Synthetic reviewer",
            account_username=signer.username,
            kind=AccessReviewItem.Kind.GROUP,
            code=str(position),
            label=f"Group {position}",
            decision=AccessReviewItem.Decision.KEEP,
        )
        for position in (1, 2)
    ]
    access.checksum = access_reviews.checksum(access, items)
    if change_access_item:
        items[0].decision = AccessReviewItem.Decision.REMOVE
    access.save()
    for item in reversed(items):
        item.review = access
        item.save()
    return audit, access


def test_check_streams_both_envelopes_and_historical_reviews_from_disabled_modules(
    signer, monkeypatch
):
    LabModule.objects.create(key="nonconformance", is_enabled=False)
    bad = _malformed(signer)
    _good(signer)
    modern = _good(signer, kind="nc_closing", record_revision=13, contributors=set())
    assert modern.version == 2
    _legacy_reviews(signer)
    monkeypatch.setattr(integrity, "CHUNK_SIZE", 1)

    report = integrity.scan_signatures()
    assert not report.problem
    assert (report.groups["sign_offs"].checked, report.groups["sign_offs"].mismatches) == (3, 1)
    assert report.groups["sign_offs"].mismatch_ids == [bad.pk]
    assert (report.groups["legacy_audit"].checked, report.groups["legacy_audit"].mismatches) == (
        1,
        0,
    )
    assert (report.groups["legacy_access"].checked, report.groups["legacy_access"].mismatches) == (
        1,
        0,
    )


def test_linked_audit_and_access_reviews_are_checked_separately(signer):
    signer.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="review_audit_records")
    )
    day = timezone.localdate() - timedelta(days=1)
    review = reviews.sign_review(
        actor=signer,
        period_from=day,
        period_to=day,
        examined=["changes"],
        outcome=Review.Outcome.NOTHING,
    )
    scope = AccessReview.Scope.STAFF
    reading = access_reviews.reading(scope)
    access = access_reviews.sign_access_review(
        actor=signer,
        scope=scope,
        expected=reading.fingerprint,
        decisions={grant.key: AccessReviewItem.Decision.KEEP for grant in reading.grants},
    )
    report = integrity.scan_signatures()
    assert not report.problem
    assert report.groups["sign_offs"].checked == 2
    assert report.groups["linked_audit"].checked == 1
    assert report.groups["linked_access"].checked == 1
    assert not report.mismatches
    review.sign_off = access.sign_off
    assert not reviews.intact(review)


def test_legacy_access_review_checksum_covers_ordered_items(signer):
    _, changed = _legacy_reviews(signer, change_access_item=True)
    report = integrity.scan_signatures()
    assert not report.problem
    assert report.groups["legacy_access"].mismatch_ids == [changed.pk]
    assert not report.groups["legacy_audit"].mismatches


def test_malformed_row_does_not_hide_later_rows_or_signed_content(signer, monkeypatch):
    first = _malformed(signer, content="Synthetic review payload")
    _malformed(signer)
    _good(signer)
    monkeypatch.setattr(integrity, "SAMPLE_LIMIT", 1)
    out = io.StringIO()
    with pytest.raises(CommandError, match="Signature discrepancies found"):
        call_command("check_signatures", stdout=out)
    assert "Sign-offs: 3 checked, 2 discrepancies." in out.getvalue()
    assert f"Row IDs: {first.pk} (1 more)." in out.getvalue()
    assert "Synthetic review payload" not in out.getvalue()
    assert not SignatureCheckState.objects.exists()


def test_incomplete_scan_preserves_the_last_full_result(admin, signer, monkeypatch):
    bad = _malformed(signer)
    (result,) = runner.run(only=[integrity.JOB_NAME])
    assert result.outcome == JobOutcome.SUCCEEDED
    assert result.counts == {"signatures_checked": 1, "signature_discrepancies": 1}
    before = integrity.signature_integrity_status(admin).completed

    future = timezone.now() + integrity.STALE_AFTER + timedelta(seconds=1)
    _good(signer)
    clock = iter([0, 0, integrity.DEFAULT_TIMEOUT + 1])
    monkeypatch.setattr(integrity, "monotonic", lambda: next(clock))
    (result,) = runner.run(only=[integrity.JOB_NAME])
    assert result.outcome == JobOutcome.FAILED

    status = integrity.signature_integrity_status(admin, now=future)
    assert status.completed == before
    assert status.completed.groups["sign_offs"].mismatch_ids == [bad.pk]
    assert status.interrupted.problem == "timeout"
    assert status.interrupted.checked == 1
    assert status.interrupted.groups["sign_offs"].mismatch_ids == [bad.pk]
    assert status.stale


def test_command_reports_incomplete_scan(monkeypatch):
    clock = iter([0, 2])
    monkeypatch.setattr(integrity, "monotonic", lambda: next(clock))
    with pytest.raises(CommandError, match="Incomplete signature check"):
        call_command("check_signatures", "--timeout", "1", stdout=io.StringIO())


def test_security_settings_displays_counts_only_with_every_region(client, admin, signer):
    bad = _malformed(signer)
    runner.run(only=[integrity.JOB_NAME])
    client.force_login(admin)
    url = reverse("security-settings")
    response = client.get(url)
    assert response.status_code == 200
    assert b"Discrepancies found" in response.content
    assert f"Row IDs: {bad.pk}".encode() in response.content

    RegionPolicy.objects.create(is_enabled=True)
    response = client.get(url)
    assert response.status_code == 200
    assert (
        b"Results cover the whole laboratory and require access to every region."
        in response.content
    )
    assert f"Row IDs: {bad.pk}".encode() not in response.content
    assert not response.context["signature_integrity"].completed

    RegionGrant.objects.create(user=admin, granted_by=admin)
    assert client.get(url).context["signature_integrity"].completed.mismatches == 1


def test_client_services_cannot_read_the_result(staff):
    with pytest.raises(PermissionDenied):
        integrity.signature_integrity_status(staff("client_services", "client_services"))
