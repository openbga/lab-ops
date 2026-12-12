"""What the module's signatures sign, including plan and action decisions, CAPA closings
and nonconformance closings (core.signoffs writes the sign-off).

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
import logging
import re
from datetime import UTC, date, datetime

from django.db import connection
from django.db.models import Q

from core import signoffs
from core.models import AuditEvent, SignOff, SignOffMeaning
from locations.quality import label

logger = logging.getLogger(__name__)

SIGNED_CHANGED = (
    "What you would sign changed after this page was opened, such as the name of an action's "
    "person or your own. Read it again before you sign."
)
PASSWORD_CHANGED = (
    "Your password changed while this page was open. Enter your password again to sign."
)


def contributors(record, kind):
    """Credit substantive work across reassignments, including superseded submissions.

    A prior decision, routing the work or changing an assignment alone isn't authorship.
    For verification it is the work done and its evidence, not planning the action, that
    the verifier examines. Read only after locking the parent, which all writers lock.
    """
    from .models import CapaAction, CorrectiveAction

    evidence = (
        "capa_action.done",
        "capa_action.evidence_added",
        "capa_action.evidence_withdrawn",
        "capa_action.record_linked",
        "capa_action.record_unlinked",
    )
    subject = Q(object_type=record._meta.label_lower, object_id=str(record.pk))
    if kind == "capa_verification":
        authors = {record.owner_id, record.finished_by_id}
        work = subject & Q(action__in=evidence)
    elif kind == "nc_closing":
        authors = {record.raised_by_id, record.effectiveness_checked_by_id}
        actions = CorrectiveAction.objects.filter(nonconformance=record)
        work = subject & ~Q(
            action__in=(
                "nonconformance.owner_changed",
                "nonconformance.status_changed",
                "nonconformance.closed",
                "nonconformance.reopened",
                "nonconformance.ticket_linked",
                "nonconformance.ticket_unlinked",
            )
        )
        work |= Q(
            object_type=CorrectiveAction._meta.label_lower,
            object_id__in=[str(pk) for pk in actions.values_list("pk", flat=True)],
        )
    else:
        authors = {record.raised_by_id}
        changes = ["capa.updated", "capa.investigation_recorded", "capa.check_planned"]
        steps = ["capa_action.added", "capa_action.updated", "capa_action.removed"]
        if kind == "capa_closing":
            authors.add(record.effectiveness_checked_by_id)
            changes.extend(
                [
                    "capa.effectiveness_recorded",
                    "capa.nonconformance_linked",
                    "capa.nonconformance_unlinked",
                ]
            )
            steps.extend(evidence)
        work = subject & Q(action__in=changes)
        work |= Q(
            object_type=CapaAction._meta.label_lower,
            object_id__in=[str(pk) for pk in record.actions.values_list("pk", flat=True)],
            action__in=steps,
        )
    authors.update(
        AuditEvent.objects.filter(work).order_by().values_list("actor_id", flat=True).distinct()
    )
    authors.discard(None)
    return authors


def laboratory_fact(record):
    """Keep both the identity and the label the signer read, even after a rename."""
    return {"id": record.laboratory_id, "label": label(record.laboratory)}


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


class Optional:
    """A value of `shape`, or null."""

    def __init__(self, shape):
        self.shape = shape


class Since:
    """A value of `shape` that closings signed before it existed do not hold: absent from those,
    and of `shape` wherever it is present (never null). _complete says which closings must hold
    it."""

    def __init__(self, shape):
        self.shape = shape


TEXT, NONBLANK, NUMBER, FLAG = "text", "nonblank", "number", "flag"
# A SHA-256 checksum as attachments.inspection writes one: 64 lowercase hexadecimal digits.
SHA256 = "sha256"
# A time as moment() writes it (ISO 8601 with its offset) and a date as day() writes it
# (YYYY-MM-DD); the _OR_BLANK kinds may also be "" (none recorded).
MOMENT, MOMENT_OR_BLANK, DAY, DAY_OR_BLANK = "moment", "moment-or-blank", "day", "day-or-blank"
PERSON = {"id": NUMBER, "name": TEXT}  # person()
SOMEONE = Optional(PERSON)
LABORATORY = Since({"id": Optional(NUMBER), "label": NONBLANK})
# A closing needs its check (result, who and when), its owner, and each action's history.
CHECK = {"result": NONBLANK, "note": TEXT, "by": PERSON, "at": MOMENT}
CLOSING = {"number": NUMBER, "note": NONBLANK}
DONE = Optional({"by": PERSON, "at": MOMENT, "note": TEXT})
# A file as a closing lists it (a nonconformance's files, a CAPA action's evidence).
FILE = {
    "id": NUMBER,
    "description": TEXT,
    "name": TEXT,
    "size": NUMBER,
    "sha256": SHA256,
    "withdrawn": FLAG,
}
# A CAPA action's evidence, which closings signed from 2026-12-03 on hold for every action.
EVIDENCE = Since(
    {
        "files": [FILE],
        "records": [
            {
                "system": TEXT,
                "record_type": TEXT,
                "scheme": TEXT,
                "identifier": TEXT,
                "label": TEXT,
            }
        ],
    }
)

# The check a CAPA's approved plan planned ("" and "" for a plan approved before checks were
# planned) and the checks recorded before the one a closing signs, which closings signed from
# 2026-12-04 on hold.
PLANNED_CHECK = Since({"what": TEXT, "from": DAY_OR_BLANK})
EARLIER_CHECKS = Since(
    [
        {
            "number": NUMBER,
            "plan_revision": NUMBER,
            "result": NONBLANK,
            "note": NONBLANK,
            "by": PERSON,
            "at": MOMENT,
        }
    ]
)

# The recurrence watch a CAPA's closing starts (recurrence.watch_facts): the laboratory's period in
# days (0: none set), with the area and source of each linked nonconformance, whose pairs it watches
# for (recurrence.signed_pairs), which closings signed from 2026-12-05 on hold together. No watch
# starts when the period is 0 or no linked nonconformance has an area.
RECURRENCE_WATCH = Since({"days": NUMBER})

# What a closing writes (capa_services.closing_facts, services.closing_facts, with the note), by
# the key naming the record: every value its pages show, each of its kind, and never null where
# closing needs it (an owner, the check, the decision on results and on a CAPA, who did what). A
# dict is an object with those keys (others may follow), a one-item list a list of such items.
CLOSING_SHAPES = {
    "capa": {
        "capa": {
            "id": NUMBER,
            "number": NONBLANK,
            "laboratory": LABORATORY,
            "title": NONBLANK,
            "problem": TEXT,
            "origin": TEXT,
            "owner": PERSON,
            "raised_at": MOMENT,
            "extent": TEXT,
            "risk_level": TEXT,
            "risk_reasoning": TEXT,
            "root_cause": TEXT,
            "root_cause_method": TEXT,
            "approved_revision": NUMBER,
        },
        "actions": [
            {
                "id": NUMBER,
                "kind": TEXT,
                "description": NONBLANK,
                "person": PERSON,
                "due_on": DAY,
                "extended": Optional({"times": NUMBER, "first_due_on": DAY}),
                "done_when": TEXT,
                "state": TEXT,
                "done": DONE,
                "verified": DONE,
                "removed": Optional({"by": PERSON, "at": MOMENT, "reason": TEXT}),
                "evidence": EVIDENCE,
            }
        ],
        "effectiveness": CHECK,
        "planned_check": PLANNED_CHECK,
        "earlier_checks": EARLIER_CHECKS,
        "nonconformances": [
            {
                "id": NUMBER,
                "number": TEXT,
                "title": TEXT,
                "status": TEXT,
                "area": Since(TEXT),
                "source": Since(NONBLANK),
            }
        ],
        "recurrence_watch": RECURRENCE_WATCH,
        "closing": CLOSING,
    },
    "nonconformance": {
        "nonconformance": {
            "id": NUMBER,
            "number": NONBLANK,
            "laboratory": LABORATORY,
            "title": NONBLANK,
            "description": TEXT,
            "source": TEXT,
            "severity": TEXT,
            "area": TEXT,
            "owner": PERSON,
            "raised_at": MOMENT,
            "containment": TEXT,
            "root_cause": TEXT,
            "similar_cases": TEXT,
        },
        "impact": {
            "decision": NONBLANK,
            "reviewed": TEXT,
            "by": PERSON,
            "at": MOMENT,
            "client_notice": TEXT,
            "client_told_on": DAY_OR_BLANK,
            "client_told_how": TEXT,
            "client_told_by": SOMEONE,
            "notice_evidence": Since(NONBLANK),
        },
        "actions": [
            {
                "id": NUMBER,
                "description": NONBLANK,
                "person": PERSON,
                "due_on": DAY,
                "status": TEXT,
                # Every action of a closed record is finished; rows written before the services
                # recorded who finished one have nobody.
                "finished": {"by": SOMEONE, "at": MOMENT, "note": TEXT},
            }
        ],
        "effectiveness": CHECK,
        "capa_decision": {
            "decision": NONBLANK,
            "note": TEXT,
            "by": PERSON,
            "at": MOMENT,
            "capas": [{"id": NUMBER, "number": TEXT, "title": TEXT, "status": TEXT}],
        },
        # Each record's identifier scheme, which closings signed from 2026-12-03 on hold for every
        # record: two records may share a number under different schemes.
        "records": [
            {
                "system": TEXT,
                "record_type": TEXT,
                "scheme": Since(TEXT),
                "identifier": TEXT,
                "label": TEXT,
                "role": TEXT,
            }
        ],
        "related": [{"number": TEXT, "title": TEXT, "how": TEXT}],
        "files": [FILE],
        "closing": CLOSING,
    },
}


def _complete(record, key):
    """What the shapes cannot say, as closing requires it (close_refusal, the services' rules):
    every action of a closed CAPA either removed, or marked done and verified, and saying so (its
    status as the page names it), and its check found it effective, with the check its plan
    planned (both what and from which day, or neither) and the checks recorded before it, each
    effective or not and numbered 1, 2, ... in order, held together or not at all; every
    action of a closed nonconformance done or cancelled, its check one that allows closing, its
    client notice agreeing with its details, and its CAPA decision with the CAPAs linked. The
    names are the models' labels: a label renamed later must still be accepted here for the
    closings signed before.

    The order of the times a closing holds is not checked: each was read from the clock of the
    server process that recorded it, and those clocks can disagree by a moment, so a genuine
    closing could seem to sign a check made after it. Times are shown as recorded."""
    from .models import (
        CLOSABLE_RESULTS,
        WATCH_LIMITS,
        ActionStatus,
        CapaActionState,
        CapaDecision,
        CapaEffectiveness,
        ClientNotice,
        Effectiveness,
        Impact,
    )

    if key == "nonconformance":
        impact, decision = record["impact"], record["capa_decision"]
        # A closing signed with schemes names one for every linked record ("" where none).
        if len({"scheme" in item for item in record["records"]}) > 1:
            return False
        told = impact["client_notice"] == ClientNotice.TOLD.label
        details = (impact["client_told_on"], impact["client_told_how"], impact["client_told_by"])
        return (
            all(
                item["status"] in {ActionStatus.DONE.label, ActionStatus.CANCELLED.label}
                for item in record["actions"]
            )
            and record["effectiveness"]["result"]
            in {Effectiveness(result).label for result in CLOSABLE_RESULTS}
            and impact["decision"] in Impact.labels
            and impact["client_notice"] in {"", *ClientNotice.labels}
            and (impact["client_notice"] or impact["decision"] != Impact.AFFECTED.label)
            # Told: at least the day (who told them and how are shown when recorded). Otherwise
            # none of the details, which the page would show beside a notice that says otherwise.
            and (bool(details[0]) if told else details == ("", "", None))
            and (
                "notice_evidence" not in impact
                or (
                    told
                    and all(details)
                    and re.fullmatch(r"CN-[0-9]{6,19}", impact["notice_evidence"])
                )
            )
            and (
                bool(decision["capas"])
                if decision["decision"] == CapaDecision.NEEDED.label
                else decision["decision"] == CapaDecision.NOT_NEEDED.label and not decision["capas"]
            )
        )
    removed, verified = CapaActionState.REMOVED.label, CapaActionState.VERIFIED.label
    # A closing signed with evidence lists it for every action (an empty list where an action has
    # none); one signed before evidence existed lists it for none.
    evidenced = {"evidence" in item for item in record["actions"]}
    # A closing signed with the planned check holds the checks before it too, and the reverse.
    if ("planned_check" in record) != ("earlier_checks" in record):
        return False
    # A closing signed with the recurrence watch holds every linked nonconformance's area and
    # source, and the reverse.
    watched = "recurrence_watch" in record
    if any(
        ("area" in item, "source" in item) != (watched, watched)
        for item in record["nonconformances"]
    ):
        return False
    # The period as the laboratory may set it (0: none set). Raising WATCH_LIMITS later keeps
    # every closing signed before valid.
    if watched and record["recurrence_watch"]["days"] > WATCH_LIMITS[1]:
        return False
    planned = record.get("planned_check", {"what": "", "from": ""})
    if bool(planned["what"].strip()) != bool(planned["from"]):
        return False
    results = set(CapaEffectiveness.labels)
    # The checks before the one signed are numbered 1, 2, ... in the order they were recorded.
    numbers = [item["number"] for item in record.get("earlier_checks", [])]
    return (
        len(evidenced) <= 1
        and numbers == list(range(1, len(numbers) + 1))
        and all(item["result"] in results for item in record.get("earlier_checks", []))
        and record["effectiveness"]["result"] == CapaEffectiveness.EFFECTIVE.label
        and all(
            (
                item["state"] == removed
                and item["removed"] is not None
                and item["done"] is None
                and item["verified"] is None
            )
            or (
                item["state"] == verified
                and item["removed"] is None
                and item["done"] is not None
                and item["verified"] is not None
            )
            for item in record["actions"]
        )
    )


def _parsed(value):
    return datetime.fromisoformat(value)


def _moment(value):
    try:
        return _parsed(value).tzinfo is not None
    except ValueError:
        return False


def _day(value):
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _shaped(value, shape):
    """Whether `value` is of `shape` (CLOSING_SHAPES): exact JSON kinds, so true is no number."""
    if isinstance(shape, Optional):
        return value is None or _shaped(value, shape.shape)
    if isinstance(shape, Since):
        return _shaped(value, shape.shape)
    if isinstance(shape, dict):
        return isinstance(value, dict) and all(
            _shaped(value[part], kind) if part in value else isinstance(kind, Since)
            for part, kind in shape.items()
        )
    if isinstance(shape, list):
        return isinstance(value, list) and all(_shaped(item, shape[0]) for item in value)
    if shape == NUMBER:
        return type(value) is int and value >= 0
    if shape == FLAG:
        return type(value) is bool
    if shape == NONBLANK:
        return isinstance(value, str) and bool(value.strip())
    if not isinstance(value, str):
        return False
    if shape in (MOMENT, MOMENT_OR_BLANK):
        return _moment(value) or (shape == MOMENT_OR_BLANK and value == "")
    if shape in (DAY, DAY_OR_BLANK):
        return _day(value) or (shape == DAY_OR_BLANK and value == "")
    if shape == SHA256:
        return re.fullmatch(r"[0-9a-f]{64}", value) is not None
    return True  # TEXT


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


def hold_people(facts, signer):
    """Hold the accounts `facts` names and the signer's FOR SHARE, in id order, until the signing
    commits: a change to one of them (a new name, saved however) waits for the signature, and one
    committed before this lock is read by what is read after it (closing_facts reads the people
    again; held_signer the signer). Called after the records' own locks, as every change that
    locks a person locks its record first. The signer's own hold (accounts.acting, FOR KEY SHARE)
    lets a save of their name through, so it is held here too."""
    from accounts.models import User

    ids = sorted({*named_people(facts), signer.pk})
    table = connection.ops.quote_name(User._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT id FROM {table} WHERE id = ANY(%s) ORDER BY id FOR SHARE", [ids])


def hold_links(link_ids):
    """Hold the records in other systems a signature names (links.ExternalRecordLink, by id) and
    their systems FOR SHARE, systems first and each in id order as links.services takes them,
    until the signing commits: a new label, address or system name waits for the signature, and
    one committed before this lock is read by what is read after it (the closing's facts are read
    again). Called after the record's own lock and hold_people."""
    from links.models import ExternalRecordLink, ExternalSystem

    ids = sorted(set(link_ids))
    if not ids:
        return
    systems = sorted(
        set(ExternalRecordLink.objects.filter(pk__in=ids).values_list("system_id", flat=True))
    )
    with connection.cursor() as cursor:
        for model, keys in ((ExternalSystem, systems), (ExternalRecordLink, ids)):
            table = connection.ops.quote_name(model._meta.db_table)
            cursor.execute(
                f"SELECT id FROM {table} WHERE id = ANY(%s) ORDER BY id FOR SHARE", [keys]
            )


def held_signer(signer):
    """The signer read again after hold_people, so the name signed is the name as held."""
    from accounts.models import User

    return User.objects.get(pk=signer.pk)


def closing_holds(closing, sign_off, record_type, record_id, key):
    """Whether a stored closing's sign-off is what closing the record wrote: intact (its checksum
    and columns match), meaning Approved, of this record, whose signed facts name this record
    (under `key`: "capa" or "nonconformance") and this closing's number, and that holds every value
    a closing of that kind writes, each of its kind (CLOSING_SHAPES: the closing note, the
    effectiveness result and each action's text never blank; a value left out is never shown as
    empty). Anything else stored there is not shown as signed."""
    if sign_off is None or (sign_off.record_type, sign_off.record_id) != (record_type, record_id):
        return False
    if sign_off.meaning != SignOffMeaning.APPROVED or not signoffs.intact(
        sign_off, strict_decode=True
    ):
        return False
    if sign_off.version == 2 and sign_off.kind != (
        "capa_closing" if key == "capa" else "nc_closing"
    ):
        return False
    record = signoffs.signed(sign_off).get("record")
    if not isinstance(record, dict):
        return False
    if not _shaped(record, CLOSING_SHAPES[key]):
        return False
    if not _complete(record, key):
        return False
    subject, signed_closing = record[key], record["closing"]
    number, signed_id = signed_closing.get("number"), subject.get("id")
    return number == closing.number and signed_id == record_id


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
        try:
            row.intact = closing_holds(row, row.sign_off, record_type, record_id, key)
            row.signed = signoffs.signed(row.sign_off)["record"] if row.intact else {}
        except Exception as error:
            # Whatever goes wrong reading one stored closing, it is not shown as signed and the
            # page still draws, with the record's other closings. Logged by id and the kind of
            # error only: an error's message could quote what was signed.
            logger.warning(
                "signed closing %s of %s %s could not be read: %s",
                row.number,
                record_type,
                record_id,
                type(error).__name__,
            )
            row.intact, row.signed = False, {}
    return rows


def decision_holds(row):
    """Return only the signed decision about this action or plan, never today's data."""
    from .capa_services import VerificationResult, evidence_checksum

    sign_off = row.sign_off
    if (
        sign_off.version != 2
        or sign_off.record_revision != row.revision
        or not signoffs.intact(sign_off)
    ):
        return False
    facts = signoffs.signed(sign_off).get("record")
    if (
        not _shaped(facts, {"capa": {"id": NUMBER, "laboratory": LABORATORY}})
        or facts["capa"]["id"] != row.capa_id
    ):
        return False
    if row.action_id is None:
        return (
            sign_off.kind == "capa_plan"
            and sign_off.meaning == SignOffMeaning.REJECTED
            and sign_off.record_type == "nonconformance.capa"
            and sign_off.record_id == row.capa_id
            and _shaped(
                facts, {"plan_revision": NUMBER, "reason": NONBLANK, "actions": [{"id": NUMBER}]}
            )
        )
    if not _shaped(
        facts,
        {
            "action": {
                "id": NUMBER,
                "description": NONBLANK,
                "done": {"by": PERSON, "at": MOMENT, "note": NONBLANK},
            },
            "note": TEXT,
            "result": TEXT,
            "evidence": EVIDENCE.shape,
            "evidence_digest": SHA256,
        },
    ):
        return False
    return (
        sign_off.kind == "capa_verification"
        and sign_off.record_type == "nonconformance.capaaction"
        and sign_off.record_id == row.action_id == facts["action"]["id"]
        and row.action.capa_id == row.capa_id
        and evidence_checksum(facts["evidence"]) == facts["evidence_digest"]
        and (
            (
                facts["result"] == VerificationResult.VERIFIED
                and sign_off.meaning == SignOffMeaning.VERIFIED
            )
            or (
                facts["result"] == VerificationResult.NOT_VERIFIED
                and sign_off.meaning == SignOffMeaning.REJECTED
                and bool(facts["note"].strip())
            )
        )
    )
