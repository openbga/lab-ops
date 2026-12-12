"""Verify the audit seal chain and seal newly recorded history."""

from core import audit_seals


class AuditSealCheckFailed(Exception):
    """The audit seal check reported a problem."""


def seal_records(*, now=None):
    result = audit_seals.seal()
    if not result.ok:
        raise AuditSealCheckFailed(result.problem)
    return {
        "audit_seals_checked": result.seals,
        "audit_records_checked": result.records,
        "audit_records_sealed": result.added,
        "audit_records_pending": result.pending,
    }
