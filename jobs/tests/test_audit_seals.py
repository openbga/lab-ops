"""Audit seal job results and failure alerts, using synthetic history."""

import io

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from core.models import AuditEvent, AuditSeal
from jobs import runner
from jobs.models import JobOutcome, JobState
from jobs.registry import AUDIT_SEAL_JOB_NAME

pytestmark = pytest.mark.django_db(transaction=True)


def test_seal_job_reports_counts_and_fails_if_a_sealed_record_changes(agent, caplog):
    event = AuditEvent.objects.create(
        actor=agent, action="example.added", object_type="example.record", object_id="1"
    )

    (first,) = runner.run(only=[AUDIT_SEAL_JOB_NAME])
    assert first.outcome == JobOutcome.SUCCEEDED
    assert first.counts == {
        "audit_seals_checked": 1,
        "audit_records_checked": 1,
        "audit_records_sealed": 1,
        "audit_records_pending": 0,
    }
    state = JobState.objects.get(name=AUDIT_SEAL_JOB_NAME)
    assert state.last_counts == first.counts

    (second,) = runner.run(only=[AUDIT_SEAL_JOB_NAME])
    assert second.counts == first.counts | {"audit_records_sealed": 0}
    state.refresh_from_db()
    last_success = state.last_succeeded_at

    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE core_auditevent DISABLE TRIGGER audit_immutable")
        try:
            AuditEvent.objects.filter(pk=event.pk).update(reason="Synthetic altered reason.")
        finally:
            cursor.execute("ALTER TABLE core_auditevent ENABLE TRIGGER audit_immutable")
    AuditEvent.objects.create(
        actor=agent, action="example.added", object_type="example.record", object_id="2"
    )

    output = io.StringIO()
    with pytest.raises(CommandError, match=f"Scheduled jobs failed: {AUDIT_SEAL_JOB_NAME}"):
        call_command("run_scheduled_jobs", "--job", AUDIT_SEAL_JOB_NAME, stdout=output)
    state.refresh_from_db()
    assert state.last_outcome == JobOutcome.FAILED
    assert state.last_error == "AuditSealCheckFailed"
    assert state.last_succeeded_at == last_success
    assert state.last_counts == {}
    assert AuditSeal.objects.count() == 1
    assert "Synthetic altered reason." not in output.getvalue() + caplog.text
