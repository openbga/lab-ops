"""Sign-offs: one person's signature on one record, kept as history (core.models.SignOff).

A module holds the actor and record, checks eligibility, revision and facts, then writes
the signature, link, change and audit event in one transaction. New signatures include
the evidence from core.signing. Original signatures retain their unversioned envelope.

What is signed is exactly `content`: the record's facts the module passes (`facts`), which record
they are of, the meaning, and the signer's id, name, username and roles as they stand at that
moment, with the time by the application's clock, as JSON with sorted keys and no spaces. Its
SHA-256 checksum is stored beside it. A record changed later does not change what was signed; a
page compares the two (intact) and shows the signed facts, not the record's current ones.

The product records who signed what, when and with what meaning. Whether that signature meets a
rule that applies to the laboratory is the laboratory's own question.
"""

import hashlib
import json
from datetime import UTC

from django.db import connection
from django.utils import timezone

from accounts.roles import ROLE_LABELS, ROLES, effective_roles

from . import signing, signing_policy
from .history import _signature
from .models import SignOff, SignOffMeaning


def roles_label(account):
    """The account's roles as a sign-off records them: "Supervisor, Technical staff". The admin
    role is named on its own (the roles its work includes are not repeated); "" for none."""
    held = effective_roles(account)
    if "admin" in held:
        return ROLE_LABELS["admin"]
    return ", ".join(ROLE_LABELS[role] for role in ROLES if role in held)


def name_of(account):
    return account.get_full_name() or account.username


def _content(*, record_type, record_id, facts, meaning, signer, signed_at, **evidence):
    document = {
        **evidence,
        "record_type": record_type,
        "record_id": record_id,
        "record": facts,
        "meaning": meaning,
        "signer": signer,
        "signed_at": signed_at.astimezone(UTC).isoformat(timespec="microseconds"),
    }
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def checksum_of(content):
    return hashlib.sha256(content.encode()).hexdigest()


def sign(
    *,
    signer,
    meaning,
    record_type,
    record_id,
    facts,
    request_ref="",
    kind=None,
    record_revision=None,
    contributors=None,
    proof=None,
    signed_at=None,
):
    """Write the locked record's signature. No kind or revision denotes an offline v1 fixture."""
    if not connection.in_atomic_block:
        raise RuntimeError("A sign-off is written in the transaction of the change it signs.")
    if meaning not in SignOffMeaning.values:
        raise ValueError(f"Unknown meaning {meaning!r}.")
    if kind is None and record_revision is None and proof is None and contributors is None:
        signing.require_offline()
        evidence = {}
    else:
        evidence = signing.evidence(
            signer=signer,
            kind=kind,
            record_revision=record_revision,
            contributors=contributors,
            proof=proof,
        )
    who = {
        "id": signer.pk,
        "name": name_of(signer),
        "username": signer.username,
        "roles": roles_label(signer),
    }
    signed_at = signed_at or timezone.now()
    content = _content(
        record_type=record_type,
        record_id=record_id,
        facts=facts,
        meaning=meaning,
        signer=who,
        signed_at=signed_at,
        **evidence,
    )
    signature = SignOff.objects.create(
        record_type=record_type,
        record_id=record_id,
        meaning=meaning,
        signed_by_id=signer.pk,
        signer_name=who["name"],
        signer_username=who["username"],
        signer_roles=who["roles"],
        signed_at=signed_at,
        content=content,
        checksum=checksum_of(content),
        request_ref=(request_ref or "")[:32],
        **evidence,
    )
    _signature(signature)
    return signature


def signed(sign_off):
    """What a sign-off signed, as the dict its content holds."""
    return json.loads(sign_off.content)


def _evidence_matches(row, document):
    if row.version == 1:
        return (
            "version" not in document
            and not row.kind
            and not row.origin
            and not row.factors
            and not row.session_factor
            and row.record_revision is None
            and row.policy_revision is None
        )
    if row.version != 2 or row.kind not in signing_policy.KIND_LABELS:
        return False
    for key in ("version", "policy_revision", "record_revision"):
        value = document.get(key)
        if type(value) is not int or value != getattr(row, key) or value < 0:
            return False
    if any(
        document.get(key) != getattr(row, key)
        for key in (
            "kind",
            "origin",
            "factors",
            "session_factor",
        )
    ):
        return False
    if row.origin == "internal":
        return not row.factors and not row.session_factor
    return row.origin == "web" and row.factors in (
        ["username", "password"],
        ["username", "password", "totp"],
    )


def intact(sign_off, *, strict_decode=False):
    """Whether the sign-off as stored still matches its checksum, and its columns match the
    content that was signed (signer, meaning, time and record). A closing reader that logs
    unexpected decoding failures itself can request that a depth error reach it."""
    if checksum_of(sign_off.content) != sign_off.checksum:
        return False
    try:
        content = signed(sign_off)
    except RecursionError:
        if strict_decode:
            raise
        return False
    except ValueError:
        return False
    if not isinstance(content, dict) or not isinstance(content.get("signer"), dict):
        return False  # well-formed JSON of another shape is not a sign-off as written
    signer = content["signer"]
    record_id, signer_id = content.get("record_id"), signer.get("id")
    return (
        _evidence_matches(sign_off, content)
        and content.get("record_type") == sign_off.record_type
        # Integers as written: JSON true is not the id 1.
        and type(record_id) is int
        and record_id == sign_off.record_id
        and content.get("meaning") == sign_off.meaning
        and type(signer_id) is int
        and signer_id == sign_off.signed_by_id
        and signer.get("name") == sign_off.signer_name
        and signer.get("username") == sign_off.signer_username
        and signer.get("roles") == sign_off.signer_roles
        and content.get("signed_at")
        == sign_off.signed_at.astimezone(UTC).isoformat(timespec="microseconds")
    )


def for_record(record_type, record_id):
    """The sign-offs of one record, oldest first."""
    return SignOff.objects.filter(record_type=record_type, record_id=record_id).order_by(
        "signed_at", "id"
    )
