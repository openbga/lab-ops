"""The row's recorded instant, the laboratory calendar, and document scheduling."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from attachments.inspection import inspect_bytes
from documents import services as documents
from documents.sample import text_pdf
from documents.selectors import in_effect
from internal_audits.tests.conftest import fresh
from internal_audits.tests.test_examined import add
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("change", ["replace", "retire"])
@pytest.mark.parametrize("commit", [False, True], ids=["rollback", "commit"])
@pytest.mark.parametrize("days_ahead", [0, 1], ids=["this-lab-day", "next-lab-day"])
def test_listing_waits_for_the_document_schedule_on_its_recorded_day(
    running, aud, sup, make_document, monkeypatch, settings, change, commit, days_ahead
):
    settings.TIME_ZONE = "America/New_York"
    instant = datetime(2026, 12, 7, 4, 30, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: instant)
    day = timezone.localdate(instant, timezone.get_default_timezone())
    with timezone.override(timezone.get_default_timezone()):
        doc = make_document()
        before = in_effect(day).get(document=doc)
        if change == "replace":
            candidate = documents.add_version(
                actor=sup,
                document=doc,
                label="4",
                change_summary="Revised log.",
                upload=inspect_bytes("synthetic.pdf", text_pdf(["Synthetic revised log"])),
                expected_revision=fresh(doc).revision,
            )
            documents.submit_version(
                reason="The revised log is ready for review.",
                actor=sup,
                document=doc,
                version_id=candidate.pk,
                expected_revision=fresh(doc).revision,
            )
            documents.approve_version(
                reason="The revised procedure covers the new checks.",
                actor=User.objects.get(username="docs_approver"),
                document=doc,
                version_id=candidate.pk,
                expected_revision=fresh(doc).revision,
            )

        def list_from_reader_zone():
            with timezone.override("Asia/Tokyo"):
                assert timezone.localdate(instant) != day
                return add(aud, running, "document", doc.number)

        effective = day + timedelta(days=days_ahead)
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                if change == "replace":
                    documents.schedule_version(
                        reason="Put the reviewed changes into effect.",
                        actor=sup,
                        document=doc,
                        version_id=candidate.pk,
                        effective_from=effective,
                        expected_revision=fresh(doc).revision,
                    )
                else:
                    documents.retire_document(
                        actor=sup,
                        document=doc,
                        retired_on=effective,
                        reason="Retired procedure.",
                        expected_revision=fresh(doc).revision,
                    )
                pid, pending = submit(pool, list_from_reader_zone)
                assert wait_until_finished_or_blocked(pid, pending) == "blocked"
                transaction.set_rollback(not commit)
            row = pending.result(timeout=20)

    expected = before.pk
    if commit and effective == day:
        expected = candidate.pk if change == "replace" else None
    assert row.added_at == instant and row.version_id == expected
    assert (
        row.version_id == in_effect(day).filter(document=doc).values_list("pk", flat=True).first()
    )
