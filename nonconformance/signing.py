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

from django.db import connection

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


# The parts a closing writes (capa_services.closing_facts, services.closing_facts, with the note),
# by the key naming the record: a dict, or a list of dicts. A nested part is given as a shape too.
CLOSING_SHAPES = {
    "capa": {
        "capa": dict,
        "actions": list,
        "effectiveness": dict,
        "nonconformances": list,
        "closing": dict,
    },
    "nonconformance": {
        "nonconformance": dict,
        "impact": dict,
        "actions": list,
        "effectiveness": dict,
        "capa_decision": {"capas": list},
        "records": list,
        "related": list,
        "files": list,
        "closing": dict,
    },
}


def _shaped(value, shape):
    """Whether `value` is a dict holding every part `shape` names, each of its kind (a list's
    items all dicts)."""
    if not isinstance(value, dict):
        return False
    for part, kind in shape.items():
        held = value.get(part)
        if isinstance(kind, dict):
            if not _shaped(held, kind):
                return False
        elif not isinstance(held, kind):
            return False
        elif kind is list and not all(isinstance(item, dict) for item in held):
            return False
    return True


def named_people(facts):
    """The ids of the people `facts` names (each as person() writes one: id and name)."""
    found = set()

    def walk(value):
        if isinstance(value, dict):
            if set(value) == {"id", "name"} and type(value["id"]) is int:
                found.add(value["id"])
                return
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(facts)
    return sorted(found)


def hold_people(facts):
    """Hold the accounts `facts` names FOR SHARE, in id order, until the signing commits: a change
    to one of them (a new name) waits for the signature, and one committed before this lock is
    read by the facts computed after it. Called after the records' own locks, as every change
    that locks a person locks its record first."""
    from accounts.models import User

    ids = named_people(facts)
    if not ids:
        return
    table = connection.ops.quote_name(User._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT id FROM {table} WHERE id = ANY(%s) ORDER BY id FOR SHARE", [ids])


def closing_holds(closing, sign_off, record_type, record_id, key):
    """Whether a stored closing's sign-off is what closing the record wrote: intact (its checksum
    and columns match), meaning Approved, of this record, whose signed facts name this record
    (under `key`: "capa" or "nonconformance"), this closing's number and a closing note, which
    every closing has, and that holds every part a closing of that kind writes, each of its kind
    (CLOSING_SHAPES: a part left out is not shown as empty). Anything else stored there is not
    shown as signed."""
    if sign_off is None or (sign_off.record_type, sign_off.record_id) != (record_type, record_id):
        return False
    if sign_off.meaning != SignOffMeaning.APPROVED or not signoffs.intact(sign_off):
        return False
    record = signoffs.signed(sign_off).get("record")
    if not isinstance(record, dict):
        return False
    if not _shaped(record, CLOSING_SHAPES[key]):
        return False
    subject, signed_closing = record[key], record["closing"]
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
