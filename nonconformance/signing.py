"""What the module's signatures sign, shared by the CAPA plan's approval and the closings of CAPAs
and nonconformances (core.signoffs writes the sign-off).

A signing page shows exactly what the signature covers and carries a checksum of it with the
signer (facts_digest): the service computes the facts again under the record's lock and refuses
the signing, before anything is written, when they differ from what the page showed. A record's
revision does not cover everything a signature names (a person's name, a linked record's title or
status), so the revision alone is not enough.

Facts hold what the page showed in words (a status as its label), people by id and name, dates as
YYYY-MM-DD and times as ISO 8601 in UTC: a signature keeps what its signer read.
"""

import hashlib
import json
from datetime import UTC

from core import signoffs
from core.models import SignOff, SignOffMeaning

SIGNED_CHANGED = (
    "What you would sign changed after this page was opened, such as the name of an action's "
    "person or your own. Read it again before you sign."
)
PASSWORD_CHANGED = (
    "Your password changed while this page was open. Enter your password again to sign."
)


def person(account):
    """A person as a signature names them: id and name (None for nobody)."""
    if account is None:
        return None
    return {"id": account.pk, "name": signoffs.name_of(account)}


def moment(value):
    """A time as a signature records it: ISO 8601 in UTC, to the second ("" for none)."""
    if value is None:
        return ""
    return value.astimezone(UTC).isoformat(timespec="seconds")


def day(value):
    return value.isoformat() if value is not None else ""


def facts_digest(facts, signer):
    """A checksum of what a signature would sign, so the page that showed it can be compared with
    what the service would sign: the facts and the signer's id and name (a person's name can
    change without the record)."""
    shown = {"facts": facts, "signer": {"id": signer.pk, "name": signoffs.name_of(signer)}}
    content = json.dumps(shown, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(content.encode()).hexdigest()


def closing_holds(closing, sign_off, record_type, record_id, key):
    """Whether a stored closing's sign-off is what closing the record wrote: intact (its checksum
    and columns match), meaning Approved, of this record, whose signed facts name this record
    (under `key`: "capa" or "nonconformance"), this closing's number and a closing note, which
    every closing has. Anything else stored there is not shown as signed."""
    if sign_off is None or (sign_off.record_type, sign_off.record_id) != (record_type, record_id):
        return False
    if sign_off.meaning != SignOffMeaning.APPROVED or not signoffs.intact(sign_off):
        return False
    record = signoffs.signed(sign_off).get("record")
    if not isinstance(record, dict):
        return False
    subject, signed_closing = record.get(key), record.get("closing")
    if not isinstance(subject, dict) or not isinstance(signed_closing, dict):
        return False
    number, signed_id = signed_closing.get("number"), subject.get("id")
    note = signed_closing.get("note")
    return (
        type(number) is int
        and number == closing.number
        and type(signed_id) is int
        and signed_id == record_id
        and isinstance(note, str)
        and bool(note.strip())
    )


def closings(rows, record_type, record_id, key):
    """A record's signed closings (`rows`), newest first, each with `sign_off` (core.models.
    SignOff), `intact` (closing_holds) and `signed` (the record facts it signed, a dict; empty
    when not intact)."""
    rows = sorted(rows, key=lambda row: row.number, reverse=True)
    stored = {
        row.pk: row for row in SignOff.objects.filter(pk__in=[row.sign_off_id for row in rows])
    }
    for row in rows:
        row.sign_off = stored.get(row.sign_off_id)
        row.intact = closing_holds(row, row.sign_off, record_type, record_id, key)
        row.signed = signoffs.signed(row.sign_off)["record"] if row.intact else {}
    return rows
