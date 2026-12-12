"""Check immutable uploads in bounded batches, including those predating configuration."""

from hashlib import sha256
from time import monotonic

from django.db import transaction

from core.audit import record_event
from jobs.actor import system_account

from . import clamd, scanning
from .models import ScanReason, ScanRequest, ScanResult
from .scan_sources import BYTE_PATHS, bytes_for, unregistered

BATCH_SIZE = 32
BUDGET_SECONDS = 30


def _register_earlier_files():
    left = BATCH_SIZE
    for source in BYTE_PATHS:
        for file in unregistered(source, left):
            scanning.register(file)
            left -= 1
            if left == 0:
                return


def _check(request):
    data = bytes_for(request.source, request.object_id)
    if data is None or len(data) != request.size or sha256(data).hexdigest() != request.sha256:
        return ScanReason.INTEGRITY
    if clamd.scan(data):
        return ScanReason.CLEAN
    return ScanReason.DETECTED


@transaction.atomic
def _record(request, reason):
    # The job runner serializes scheduled runs. Recheck here too so a second worker
    # cannot replace the first result or record a second audit event.
    locked = ScanRequest.objects.select_for_update().get(pk=request.pk)
    if ScanResult.objects.filter(request=locked).exists():
        return False
    scanning.complete(locked, reason=reason)
    record_event(
        actor=system_account(),
        action="attachment.scan_completed",
        obj=locked,
        after={"result": reason.value or "clean"},
        reason="Scheduled file scan",
    )
    return True


def run(now):
    """Scanner timeouts and incomplete replies leave the file pending and fail this job."""
    if not scanning.enabled():
        return {}
    deadline = monotonic() + BUDGET_SECONDS
    _register_earlier_files()
    clean = quarantined = errors = 0
    pending = ScanRequest.objects.filter(result__isnull=True).order_by("pk")
    for request in pending[:BATCH_SIZE]:
        if monotonic() >= deadline:
            break
        try:
            # No database transaction or record lock spans the socket exchange.
            reason = _check(request)
        except clamd.ScannerUnavailable:
            errors += 1
            if errors >= 3:
                break
            continue
        if _record(request, reason):
            if reason == ScanReason.CLEAN:
                clean += 1
            else:
                quarantined += 1
    if errors:
        raise clamd.ScannerUnavailable
    return {
        "files_clean": clean,
        "files_quarantined": quarantined,
        "files_pending": pending.count(),
    }
