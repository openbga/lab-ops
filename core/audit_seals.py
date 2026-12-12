"""Seal the four append-only histories in batches and verify the chain.

One membership row per record, in the order hashed. Selection by absence of membership
also finds backdated entries, random UUIDs and lower keys committed after a previous run.
A database owner can rewrite an unkeyed chain or remove its tail. Keep signed checkpoints
separately and supply one when verifying a restore or checking for such changes.
"""

import hashlib
import json
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
from uuid import UUID

from django.core.signing import BadSignature, Signer
from django.db import DatabaseError, connection, transaction
from django.db.models import Exists, OuterRef, TextField
from django.db.models.functions import Cast
from django.utils import timezone

from accounts.models import SignInEvent

from .concurrency import one_reading
from .models import AccessRecord, AuditEvent, AuditSeal, AuditSealMember, SignOff
from .signoffs import checksum_of

BATCH_SIZE = 500
READ_SIZE = 50
CHECKPOINT_LIMIT = 1024
_GENESIS = "0" * 64
_SALT = "openbga.lab_ops.audit_seal.v1"

# Version one's field order is part of the format. Omit no stored column, including
# attribution IDs. Never follow a relationship to its current (possibly changed) value.
_FIELDS = {
    "change": (
        AuditEvent,
        "id occurred_at actor_id action object_type object_id before after reason request_ref",
    ),
    "access": (
        AccessRecord,
        "id occurred_at account_id capacity kind ticket_id object_type object_id request_ref "
        "emergency_use_id assistant_connection_id",
    ),
    "sign_in": (
        SignInEvent,
        "id user_id occurred_at kind factor ending session user_agent address",
    ),
    "sign_off": (
        SignOff,
        "id record_type record_id meaning version kind factors session_factor record_revision "
        "policy_revision origin signed_by_id signer_name signer_username signer_roles signed_at "
        "content checksum request_ref",
    ),
}


class _Mismatch(Exception):
    """Only fixed descriptions may leave the verifier."""


def _encode(value):
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat(timespec="microseconds")
    if isinstance(value, UUID):
        return str(value)
    raise TypeError


def _json(values):
    return json.dumps(values, default=_encode, separators=(",", ":"), ensure_ascii=True)


def _header(row):
    return [
        _SALT,
        row.number,
        row.sealed_at,
        row.record_count,
        row.records_hash,
        row.previous_hash,
    ]


def _seal_hash(row):
    return hashlib.sha256(_json(_header(row)).encode()).hexdigest()


def _checkpoint(row):
    return _json([*_header(row), row.seal_hash])


@dataclass
class Result:
    problem: str = ""
    records: int = 0
    pending: int = 0
    added: int = 0
    latest: AuditSeal | None = None

    @property
    def seals(self):
        return self.latest.number if self.latest else 0

    @property
    def ok(self):
        return not self.problem

    def checkpoint(self):
        if not self.ok or self.latest is None:
            raise ValueError("A checkpoint requires a verified seal.")
        return Signer(salt=_SALT).sign(_checkpoint(self.latest))


def _anchor(token):
    if token is None:
        return None
    if isinstance(token, str) and token.isascii() and len(token) <= CHECKPOINT_LIMIT:
        try:
            return Signer(salt=_SALT).unsign(token)
        except BadSignature:
            pass
    raise _Mismatch("The audit seal checkpoint signature is invalid.")


def _exact_values(query):
    # Read PostgreSQL jsonb as text. Decoding via JSONField silently rounds some
    # stored numbers to the same Python float. Preserve the full inet prefix too.
    joined = query.model is AuditSealMember
    if joined or query.model is AuditEvent:
        prefix = "change__" if joined else ""
        query = query.defer(prefix + "before", prefix + "after").annotate(
            _before=Cast(prefix + "before", TextField()),
            _after=Cast(prefix + "after", TextField()),
        )
    if joined or query.model is SignInEvent:
        address = "sign_in__address" if joined else "address"
        query = query.defer(address).annotate(_address=Cast(address, TextField()))
    return query


def _record_hash(history, row, source):
    if row is None:
        raise _Mismatch("A sealed audit record is missing.")
    if history == "sign_off" and checksum_of(row.content) != row.checksum:
        raise _Mismatch("A sign-off does not match its recorded checksum.")
    values = [
        getattr(source, "_" + name)
        if name in ("before", "after", "address")
        else getattr(row, name)
        for name in _FIELDS[history][1].split()
    ]
    return hashlib.sha256(_json([history, values]).encode()).digest()


def _previous(result):
    return result.latest.seal_hash if result.latest else _GENESIS


def _verify(anchor):
    # Both cursors stream in seal order. Each record is read with its membership,
    # without a query per seal, per record or per related account.
    rows = AuditSeal.objects.order_by("number").iterator(chunk_size=READ_SIZE)
    query = AuditSealMember.objects.select_related(*_FIELDS).order_by("seal_id", "pk")
    members = _exact_values(query).iterator(chunk_size=READ_SIZE)
    # A mismatch can end either cursor early. Close it before the transaction rolls back.
    with closing(rows), closing(members):
        return _check_chain(rows, members, anchor)


def _check_chain(rows, members, anchor):
    result = Result()
    for row in rows:
        if row.number != result.seals + 1 or row.previous_hash != _previous(result):
            raise _Mismatch("There is a gap or a broken link in the audit seal chain.")
        if row.seal_hash != _seal_hash(row):
            raise _Mismatch("An audit seal does not match its recorded hash.")
        digest = hashlib.sha256()
        for _ in range(row.record_count):
            member = next(members, None)
            if member is None or member.seal_id != row.number:
                raise _Mismatch("An audit seal is missing records or has unexpected members.")
            for history in _FIELDS:
                if getattr(member, history + "_id") is not None:
                    digest.update(_record_hash(history, getattr(member, history), member))
                    break
        if digest.hexdigest() != row.records_hash:
            raise _Mismatch("The audit records do not match their seal.")
        if anchor is not None and anchor == _checkpoint(row):
            anchor = None
        result.records += row.record_count
        result.latest = row
    if next(members, None) is not None:
        raise _Mismatch("There are audit records without their expected seal.")
    if anchor is not None:
        raise _Mismatch("The signed checkpoint is missing from the audit seal chain.")
    return result


def _unsealed():
    for history, (model, _) in _FIELDS.items():
        covered = AuditSealMember.objects.filter(**{history: OuterRef("pk")})
        query = model.objects.filter(~Exists(covered)).order_by("pk")
        with closing(_exact_values(query).iterator(chunk_size=READ_SIZE)) as rows:
            for row in rows:
                yield history, row.pk, _record_hash(history, row, row)


def _append(result, records):
    for batch in batched(records, BATCH_SIZE, strict=False):
        digest = hashlib.sha256()
        members = []
        row = AuditSeal(
            number=result.seals + 1,
            sealed_at=timezone.now(),
            record_count=len(batch),
            previous_hash=_previous(result),
        )
        for history, key, record_hash in batch:
            digest.update(record_hash)
            members.append(AuditSealMember(seal=row, **{history + "_id": key}))
        row.records_hash = digest.hexdigest()
        row.seal_hash = _seal_hash(row)
        row.save(force_insert=True)
        AuditSealMember.objects.bulk_create(members)
        result.latest = row
        result.records += len(batch)
        result.added += len(batch)


def _run(*, writing, checkpoint):
    try:
        anchor = _anchor(checkpoint)
        # A failed read inside a caller's transaction rolls back to our savepoint.
        nested = connection.in_atomic_block
        with transaction.atomic() if writing or nested else one_reading():
            if writing:
                # Only seal writers take this lock. Wait before reading the tip, even
                # on an empty installation. Never hold a lock on a source history row.
                with connection.cursor() as cursor:
                    cursor.execute("SHOW transaction_isolation")
                    if cursor.fetchone()[0] != "read committed":
                        raise _Mismatch("Sealing audit records requires read committed isolation.")
                    cursor.execute(
                        "LOCK TABLE core_auditseal, core_auditsealmember "
                        "IN SHARE ROW EXCLUSIVE MODE"
                    )
            result = _verify(anchor)
            if writing:
                with closing(_unsealed()) as records:
                    _append(result, records)
            result.pending = (
                sum(model.objects.count() for model, _ in _FIELDS.values()) - result.records
            )
            if result.pending < 0:
                raise _Mismatch("There are fewer audit records than the seals cover.")
            return result
    except _Mismatch as error:
        return Result(problem=str(error))
    except DatabaseError, TypeError, ValueError, OverflowError, RecursionError:
        return Result(problem="The audit seal check could not read or process the records.")


def verify(*, checkpoint=None):
    """Check sealed records in one reading, optionally against a signed earlier seal."""
    return _run(writing=False, checkpoint=checkpoint)


def seal(*, checkpoint=None):
    """Verify and extend the chain atomically. Refuse to extend a damaged chain."""
    return _run(writing=True, checkpoint=checkpoint)
