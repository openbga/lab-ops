"""Sign-offs: one person's signature on one record, kept as history (core.models.SignOff).

A module that asks for a signature (controlled documents: documents.services) decides who may
sign and checks the password entered again at signing (accounts.confirmation via the module's
form), holds the acting account (accounts.acting.hold_actor) and locks its record, and then calls
sign() in the same transaction as the change the signature makes and its audit event.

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


def _content(*, record_type, record_id, facts, meaning, signer, signed_at):
    document = {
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


def sign(*, signer, meaning, record_type, record_id, facts, request_ref=""):
    """Write `signer`'s sign-off of the record (`record_type`, `record_id`) whose facts are
    `facts` (a JSON-serializable dict: what the signer was shown and signs), with `meaning`
    (SignOffMeaning). `signer` is the account as the caller's transaction holds it; the caller
    has decided that it may sign and checked its password. Returns the SignOff."""
    if not connection.in_atomic_block:
        raise RuntimeError("A sign-off is written in the transaction of the change it signs.")
    if meaning not in SignOffMeaning.values:
        raise ValueError(f"Unknown meaning {meaning!r}.")
    signed_at = timezone.now()
    who = {
        "id": signer.pk,
        "name": name_of(signer),
        "username": signer.username,
        "roles": roles_label(signer),
    }
    content = _content(
        record_type=record_type,
        record_id=record_id,
        facts=facts,
        meaning=meaning,
        signer=who,
        signed_at=signed_at,
    )
    return SignOff.objects.create(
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
    )


def signed(sign_off):
    """What a sign-off signed, as the dict its content holds."""
    return json.loads(sign_off.content)


def intact(sign_off):
    """Whether the sign-off as stored still matches its checksum, and its columns match the
    content that was signed (signer, meaning, time and record)."""
    if checksum_of(sign_off.content) != sign_off.checksum:
        return False
    try:
        content = signed(sign_off)
    except ValueError:
        return False
    if not isinstance(content, dict) or not isinstance(content.get("signer"), dict):
        return False  # well-formed JSON of another shape is not a sign-off as written
    signer = content["signer"]
    record_id, signer_id = content.get("record_id"), signer.get("id")
    return (
        content.get("record_type") == sign_off.record_type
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
