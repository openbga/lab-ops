"""Scan history for files the caller is already authorized to see.

Only require_available may authorize release. A list's scan labels are a snapshot.
"""

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db.models import OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce

from .models import ScanReason, ScanRequest, ScanResult
from .scan_sources import identity, metadata


class FileHeld(PermissionDenied):
    """The file may not be released."""


class IntegrityMismatch(FileHeld):
    """The bytes do not match the original file or the file submitted for scanning."""


@dataclass(frozen=True)
class ScanState:
    code: str
    label: str
    available: bool
    reason: str = ""

    @property
    def description(self):
        return f"{self.label}. {self.reason}" if self.reason else self.label


_NOT_SCANNED = ScanState("not_scanned", "Not scanned", True)
_PENDING = ScanState("pending", "Awaiting scan", False)
_CLEAN = ScanState("clean", ScanReason.CLEAN.label, True)


def enabled() -> bool:
    return bool(settings.ATTACHMENT_SCANNER_SOCKET)


def register(file) -> ScanRequest | None:
    """Queue once inside the upload transaction. Existing holds survive disabling."""
    if not enabled():
        return None
    source, pk = identity(file)
    size, digest = metadata(file)
    request, _ = ScanRequest.objects.get_or_create(
        source=source, object_id=pk, defaults={"size": size, "sha256": digest}
    )
    file.__dict__.pop("_scan_outcome", None)
    return request


def complete(request: ScanRequest, *, reason: str = "") -> ScanResult:
    """Append the job's definitive result in the same transaction as its audit event."""
    return ScanResult.objects.create(request=request, reason=ScanReason(reason))


def _outcomes():
    # No row means never queued. A row without a result is pending even if
    # scanning has since been disabled. Only a completed clean scan stores ''.
    return ScanRequest.objects.annotate(outcome=Coalesce("result__reason", Value(_PENDING.code)))


def _state(outcome) -> ScanState:
    if outcome is None:
        return _PENDING if enabled() else _NOT_SCANNED
    if outcome == _PENDING.code:
        return _PENDING
    if outcome == ScanReason.CLEAN:
        return _CLEAN
    return ScanState("quarantined", "Quarantined", False, ScanReason(outcome).label)


def with_scan_state(queryset):
    """Annotate a metadata queryset, including a queryset used for Prefetch."""
    outcomes = _outcomes().filter(source=queryset.model._meta.label_lower, object_id=OuterRef("pk"))
    return queryset.annotate(_scan_outcome=Subquery(outcomes.values("outcome")))


def preload(files):
    """Load scan states for an iterable of authorized files in one metadata query."""
    files = list(files)
    grouped = defaultdict(set)
    for file in files:
        source, pk = identity(file)
        grouped[source].add(pk)
    if grouped:
        condition = Q()
        for source, ids in grouped.items():
            condition |= Q(source=source, object_id__in=ids)
        rows = _outcomes().filter(condition).values_list("source", "object_id", "outcome")
        outcomes = {(source, pk): outcome for source, pk, outcome in rows}
        for file in files:
            file._scan_outcome = outcomes.get(identity(file))
    return files


def _lookup(file):
    source, pk = identity(file)
    try:
        request = _outcomes().get(source=source, object_id=pk)
    except ScanRequest.DoesNotExist:
        return _state(None), None
    return _state(request.outcome), request


def state(file) -> ScanState:
    """Display only. Templates may reuse a prefetched result."""
    if hasattr(file, "_scan_outcome"):
        return _state(file._scan_outcome)
    return _lookup(file)[0]


def require_available(file, data=None) -> None:
    """Recheck the hold and verify the exact bytes before serving or exporting."""
    current, request = _lookup(file)
    if not current.available:
        raise FileHeld(current.reason or current.label)
    if data is not None:
        facts = len(data), sha256(data).hexdigest()
        if facts != metadata(file) or (
            request is not None and facts != (request.size, request.sha256)
        ):
            raise IntegrityMismatch(ScanReason.INTEGRITY.label)
