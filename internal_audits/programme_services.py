"""Changes to audit programmes: a programme's details, its items, and its approval.

Every change runs in one transaction that holds the acting account first (accounts.acting), then
the module's switch (core.modules.lock_enabled), then locks the programme, compares the revision
the page showed, decides who may make the change from the programme and the account as they stand
under those locks, writes the change and its audit event (values before and after) and advances the
programme's revision. A change to an item locks the programme first, so one revision guards
everything the programme's page shows of it.

Who does what (docs/product.md "Audit programme"): every staff role reads every programme.
Supervisors and holders of Can conduct internal audits ("audit staff") keep it: its title, period
and approach, and its items, each with how many audits fall due in the period, what that frequency
takes into account and why; an item is removed with a reason, never deleted. A supervisor approves
it with a sign-off (meaning Approved) that signs the programme and its
items as the page showed them; each approval is a revision, kept with its sign-off. Any change
after an approval marks the programme Changed since approval until it is approved again. Audits
are planned only from items an approval has included (internal_audits.services, the audit's plan).

Locks are taken in this order: the acting account, this module's switch, the programme, the
signer's account (an approval), then its items. An audit's plan locks the audit, the people it
names and then the items it is planned from (FOR SHARE); no change here locks an audit.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Max
from django.http import Http404
from django.utils import timezone

from accounts.acting import acting_change
from accounts.roles import require_staff
from core import history, signing_policy, signoffs
from core.audit import record_event
from core.models import SignOffMeaning
from core.modules import lock_enabled
from core.signing import signing_attempt
from desk.permissions import is_supervisor
from jobs.locks import share_lock
from locations import quality
from locations.models import PerformingLaboratory
from nonconformance import signing
from nonconformance.signing import (
    SIGNED_CHANGED,
    day,
    facts_digest,
    held_signer,
    hold_people,
    moment,
)

from . import services
from .models import (
    AUDITS_DUE_LIMIT,
    PERIOD_DAYS_LIMIT,
    PROGRAMME_PREFIX,
    Factor,
    Programme,
    ProgrammeApproval,
    ProgrammeItem,
    ProgrammeStatus,
)

MODULE = services.MODULE
SIGNED_RECORD = "internal_audits.programme"
STALE = "This programme changed after you opened it. Reload it and review the latest details."
KEEPER = "Supervisors and holders of Can conduct internal audits keep the audit programme."
APPROVER = "A supervisor approves the audit programme."
ITEM_GONE = "This item was removed from the programme."
APPROVED_ALREADY = "The programme is approved as it stands. It is approved again after a change."
NO_ITEMS = "Add at least one area or process to the programme before approving it."
UNCHANGED = "Change at least one detail before saving."
ITEM_LIMIT = 100  # items on one programme, removed ones not counted
FACTOR_LABELS = dict(Factor.choices)

_text = services._text
_reason = services._reason
_current_actor = services._current_actor
_date = services._date
kept_text = services.kept_text


# ------------------------------------------------------------------------------ who


def can_keep(user):
    """Audit staff: a supervisor or a holder of Can conduct internal audits."""
    return services.can_conduct(user)


def can_approve(user):
    return is_supervisor(user)


def live_items(programme):
    return ProgrammeItem.objects.filter(programme=programme, removed_at__isnull=True)


def approve_refusal(programme, live_count=None, *, user=None):
    """Why the programme cannot be approved now ("" when it can): it has changed since its last
    approval (or was never approved), and it has at least one item."""
    if programme.status == ProgrammeStatus.APPROVED:
        return APPROVED_ALREADY
    live_count = live_items(programme).count() if live_count is None else live_count
    if not live_count:
        return NO_ITEMS
    if (
        user
        and signing_policy.is_independent("audit_programme")
        and user.pk in contributors(programme)
    ):
        return "A supervisor who did no work on this programme must approve it."
    return ""


# ------------------------------------------------------------------------------ helpers


def _lock(actor, programme, expected_revision, item=None):
    """(programme, actor): the programme locked for a change and the acting account read after the
    lock, once the module, the account and the revision are checked. A change to `item` that was
    removed meanwhile says so, before the revision: a removed item never changes again, and its
    removal locked the programme, so the reading under this lock is the last."""
    require_staff(actor)
    lock_enabled(MODULE)
    locked = (
        Programme.objects.select_for_update().filter(pk=getattr(programme, "pk", programme)).first()
    )
    if locked is None:
        raise Http404("No such programme.")
    actor = _current_actor(actor)
    if item is not None and (
        ProgrammeItem.objects.filter(
            pk=getattr(item, "pk", item), programme=locked, removed_at__isnull=False
        ).exists()
    ):
        raise ValidationError(ITEM_GONE)
    if expected_revision is None or locked.revision != expected_revision:
        raise ValidationError(STALE)
    history.track("programme", locked)
    return locked, actor


def _keeping(actor, programme, expected_revision, item=None):
    locked, actor = _lock(actor, programme, expected_revision, item=item)
    if not can_keep(actor):
        raise PermissionDenied(KEEPER)
    return locked, actor


def _save(programme, changed=True):
    """Advance the revision; a change to an approved programme waits for approval again."""
    if changed and programme.status == ProgrammeStatus.APPROVED:
        programme.status = ProgrammeStatus.CHANGED
    programme.revision += 1
    programme.save()


def _event(actor, action, programme, before=None, after=None, reason=""):
    record_event(
        actor=actor, action=action, obj=programme, before=before, after=after, reason=reason
    )


def _details(title, period_from, period_to, approach):
    details = {
        "title": _text(title, "title", "A title", 160),
        "period_from": _date(period_from, "period_from", "the first day of the period"),
        "period_to": _date(period_to, "period_to", "the last day of the period"),
        "approach": _text(
            approach, "approach", "The methods, responsibilities and reporting", 4000
        ),
    }
    if details["period_to"] < details["period_from"]:
        raise ValidationError({"period_to": "Choose the first day or a later one."})
    if (details["period_to"] - details["period_from"]).days + 1 > PERIOD_DAYS_LIMIT:
        raise ValidationError({"period_to": "A programme covers at most three years."})
    return details


def programme_payload(programme):
    """What an audit event records of a programme's details, by value."""
    return {
        "title": programme.title,
        "period_from": day(programme.period_from),
        "period_to": day(programme.period_to),
        "approach": programme.approach,
    }


def _factors(values):
    """The factors chosen, each once, in the list's order."""
    chosen = set()
    for value in values or ():
        if value not in FACTOR_LABELS:
            raise ValidationError({"factors": "Choose from the list."})
        chosen.add(value)
    return [value for value in FACTOR_LABELS if value in chosen]


def _item_values(area, processes, requirements, audits_due, factors, reason):
    if type(audits_due) is not int or not 1 <= audits_due <= AUDITS_DUE_LIMIT:
        raise ValidationError(
            {"audits_due": f"Choose from 1 to {AUDITS_DUE_LIMIT} audits in the period."}
        )
    return {
        "area": _text(area, "area", "The area", 80),
        "processes": _text(processes, "processes", "The processes", 1000, required=False),
        "requirements": _text(
            requirements, "requirements", "The requirements and documents", 2000, required=False
        ),
        "audits_due": audits_due,
        "factors": _factors(factors),
        "reason": _text(reason, "reason", "The reason for the frequency", 1000),
    }


def item_payload(item):
    """What an audit event records of an item, by value."""
    return {
        "item_id": item.pk,
        "number": item.number,
        "laboratory_id": item.laboratory_id,
        "area": item.area,
        "processes": item.processes,
        "requirements": item.requirements,
        "audits_due": item.audits_due,
        "factors": list(item.factors),
        "reason": item.reason,
    }


def _locked_item(programme, item):
    locked = (
        ProgrammeItem.objects.select_for_update()
        .filter(pk=getattr(item, "pk", item), programme=programme)
        .first()
    )
    if locked is None:
        raise Http404("No such item.")
    if locked.removed_at is not None:
        raise ValidationError(ITEM_GONE)
    return locked


# ------------------------------------------------------------------------------ the programme


@acting_change
@history.change
def create_programme(*, actor, title, period_from, period_to, approach):
    """Write a new programme (audit staff): a Draft, with no items yet."""
    require_staff(actor)
    lock_enabled(MODULE)
    actor = _current_actor(actor)
    if not can_keep(actor):
        raise PermissionDenied(KEEPER)
    details = _details(title, period_from, period_to, approach)
    programme = Programme.objects.create(**details, created_by=actor)
    history.track("programme", programme, created=True)
    programme.number = f"{PROGRAMME_PREFIX}{programme.pk:06d}"
    programme.save(update_fields=["number"])
    _event(
        actor,
        "audit_programme.created",
        programme,
        after={"number": programme.number, **programme_payload(programme)},
    )
    return programme


@acting_change
@history.change
def update_programme(
    *, actor, programme, expected_revision, title, period_from, period_to, approach, reason=""
):
    """Change a programme's title, period or approach (audit staff), with a reason."""
    programme, actor = _keeping(actor, programme, expected_revision)
    details = _details(title, period_from, period_to, approach)
    details = {
        name: kept_text(value, getattr(programme, name)) if isinstance(value, str) else value
        for name, value in details.items()
    }
    reason = _reason(reason)
    before = programme_payload(programme)
    for name, value in details.items():
        setattr(programme, name, value)
    after = programme_payload(programme)
    if after == before:
        raise ValidationError(UNCHANGED)
    status = programme.status
    _save(programme)
    _event(
        actor,
        "audit_programme.updated",
        programme,
        before={**before, "status": status},
        after={**after, "status": programme.status},
        reason=reason,
    )
    return programme


# ------------------------------------------------------------------------------ items


@acting_change
@history.change(propagate_reason=True)
def add_item(
    *,
    actor,
    programme,
    expected_revision,
    area,
    processes,
    requirements,
    audits_due,
    factors,
    reason,
    laboratory=None,
):
    """Add an area, process or requirement to the programme (audit staff), numbered after the last
    one. Audits are planned from it once an approval includes it."""
    programme, actor = _keeping(actor, programme, expected_revision)
    values = _item_values(area, processes, requirements, audits_due, factors, reason)
    if live_items(programme).count() >= ITEM_LIMIT:
        raise ValidationError(f"A programme holds at most {ITEM_LIMIT} items.")
    last = ProgrammeItem.objects.filter(programme=programme).aggregate(last=Max("number"))
    values["laboratory"] = quality.resolve_laboratory(laboratory)
    item = ProgrammeItem.objects.create(
        programme=programme, number=(last["last"] or 0) + 1, added_by=actor, **values
    )
    status = programme.status
    _save(programme)
    _event(
        actor,
        "audit_programme.item_added",
        programme,
        before={"status": status},
        after={**item_payload(item), "status": programme.status},
    )
    return item


@acting_change
@history.change(reason_field="change_reason")
def update_item(
    *,
    actor,
    programme,
    expected_revision,
    item,
    area,
    processes,
    requirements,
    audits_due,
    factors,
    reason,
    laboratory=quality.UNCHANGED,
    change_reason="",
):
    """Change an item that is not removed (audit staff), with a reason for the change."""
    programme, actor = _keeping(actor, programme, expected_revision, item=item)
    item = _locked_item(programme, item)
    values = _item_values(area, processes, requirements, audits_due, factors, reason)
    values = {
        name: kept_text(value, getattr(item, name)) if isinstance(value, str) else value
        for name, value in values.items()
    }
    values["laboratory"] = quality.resolve_laboratory(laboratory, current_id=item.laboratory_id)
    change_reason = _text(
        change_reason,
        "change_reason",
        "A reason for the change",
    )
    before = item_payload(item)
    for name, value in values.items():
        setattr(item, name, value)
    after = item_payload(item)
    if after == before:
        raise ValidationError(UNCHANGED)
    item.save()
    status = programme.status
    _save(programme)
    _event(
        actor,
        "audit_programme.item_updated",
        programme,
        before={**before, "status": status},
        after={**after, "status": programme.status},
        reason=change_reason,
    )
    return item


@acting_change
@history.change
def remove_item(*, actor, programme, expected_revision, item, reason):
    """Remove an item from the programme (audit staff), with a reason. The row is kept, and the
    audits planned from it keep it on their plan."""
    programme, actor = _keeping(actor, programme, expected_revision, item=item)
    item = _locked_item(programme, item)
    reason = _reason(reason)
    item.removed_at, item.removed_by, item.removal_reason = timezone.now(), actor, reason
    item.save(update_fields=["removed_at", "removed_by", "removal_reason"])
    status = programme.status
    _save(programme)
    _event(
        actor,
        "audit_programme.item_removed",
        programme,
        before={"item_id": item.pk, "number": item.number, "status": status},
        after={"item_id": item.pk, "number": item.number, "status": programme.status},
        reason=reason,
    )
    return item


# ------------------------------------------------------------------------------ approval


# What approving a programme signs (programme_services.approval_facts), each value of its kind.
REVISION_SHAPE = {
    "programme": {
        "id": signing.NUMBER,
        "number": signing.NONBLANK,
        "title": signing.NONBLANK,
        "period_from": signing.DAY,
        "period_to": signing.DAY,
        "approach": signing.NONBLANK,
    },
    "revision": signing.NUMBER,
    "items": [
        {
            "id": signing.NUMBER,
            "number": signing.NUMBER,
            "area": signing.NONBLANK,
            "laboratory": signing.LABORATORY,
            "processes": signing.TEXT,
            "requirements": signing.TEXT,
            "audits_due": signing.NUMBER,
            "factors": [signing.NONBLANK],
            "reason": signing.NONBLANK,
            "first_approved_in": signing.NUMBER,
        }
    ],
    "removed": [
        {
            "id": signing.NUMBER,
            "number": signing.NUMBER,
            "area": signing.NONBLANK,
            "laboratory": signing.LABORATORY,
            "reason": signing.NONBLANK,
            "removed_at": signing.MOMENT,
        }
    ],
}


def signed_approval(approval, sign_off, programme):
    """What a stored approval signed (the approval_facts record), when its sign-off is what
    approving the programme wrote: intact, meaning Approved, of this programme, whose signed facts
    name this programme and this revision number. None for anything else stored there: it is not
    shown as signed."""
    if sign_off is None or (sign_off.record_type, sign_off.record_id) != (
        SIGNED_RECORD,
        programme.pk,
    ):
        return None
    if sign_off.version >= 2 and sign_off.kind != "audit_programme":
        return None
    if sign_off.meaning != SignOffMeaning.APPROVED or not signoffs.intact(sign_off):
        return None
    record = signoffs.signed(sign_off).get("record")
    if not isinstance(record, dict) or not isinstance(record.get("programme"), dict):
        return None
    number, signed_id = record.get("revision"), record["programme"].get("id")
    if type(number) is not int or number != approval.number:
        return None
    if type(signed_id) is not int or signed_id != programme.pk:
        return None
    # Every value an approval writes, each of its kind, with at least one item (an approval needs
    # one): anything less is not shown as what was approved.
    if not signing._shaped(record, REVISION_SHAPE) or not record["items"]:
        return None
    return record


def approval_facts(programme):
    """What an approval signs, as the approval page shows it: the programme's details, the revision
    it becomes, each item that is not removed (with the revision that first approved it, 0 for
    one this approval includes first) and each removed item with its reason. Dates as YYYY-MM-DD
    and times in UTC; no person but the signer."""
    items = list(
        ProgrammeItem.objects.filter(programme=programme)
        .select_related("laboratory")
        .order_by("number")
    )
    return {
        "programme": {
            "id": programme.pk,
            "number": programme.number,
            "title": programme.title,
            "period_from": day(programme.period_from),
            "period_to": day(programme.period_to),
            "approach": programme.approach,
        },
        "revision": programme.approved_revision + 1,
        "items": [
            {
                "id": item.pk,
                "laboratory": signing.laboratory_fact(item),
                "number": item.number,
                "area": item.area,
                "processes": item.processes,
                "requirements": item.requirements,
                "audits_due": item.audits_due,
                "factors": [FACTOR_LABELS.get(value, value) for value in item.factors],
                "reason": item.reason,
                "first_approved_in": item.approved_in or 0,
            }
            for item in items
            if item.removed_at is None
        ],
        "removed": [
            {
                "id": item.pk,
                "laboratory": signing.laboratory_fact(item),
                "number": item.number,
                "area": item.area,
                "reason": item.removal_reason,
                "removed_at": moment(item.removed_at),
            }
            for item in items
            if item.removed_at is not None
        ],
    }


def contributors(programme):
    changes = services._events(programme).exclude(action="audit_programme.approved")
    return {programme.created_by_id, *changes.values_list("actor_id", flat=True)}


@signing_attempt
@acting_change
@history.change(propagate_reason=True)
def approve(
    *,
    actor,
    programme,
    expected_revision,
    proof=None,
    password_hash=None,
    shown_digest=None,
    request_ref="",
    reason="",
):
    """A supervisor approves the programme as it stands (meaning Approved): a new revision whose
    sign-off holds approval_facts. Items it includes for the first time are approved in it, and
    audits can be planned from them. The signer must confirm the facts shown on the page."""
    programme, signer = _lock(actor, programme, expected_revision)
    if not can_approve(signer):
        raise PermissionDenied(APPROVER)
    services._signer(signer, password_hash)
    if refusal := approve_refusal(programme):
        raise ValidationError(refusal)
    # Every change to an item locks the programme first, so what is read here is what is signed.
    # The signer is held, and read again under that hold, so the name signed is theirs until this
    # commits.
    hold_people({}, signer)
    signer = held_signer(signer)
    services._signer(signer, password_hash)
    if not can_approve(signer):
        raise PermissionDenied(APPROVER)
    # Keep the names shown in this revision stable while signing, including removed items.
    share_lock(PerformingLaboratory, programme.items.values_list("laboratory_id", flat=True))
    facts = approval_facts(programme)
    if shown_digest is not None and facts_digest(facts, signer) != shown_digest:
        raise ValidationError(SIGNED_CHANGED)
    revision = facts["revision"]
    sign_off = signoffs.sign(
        signer=signer,
        meaning=SignOffMeaning.APPROVED,
        record_type=SIGNED_RECORD,
        record_id=programme.pk,
        facts=facts,
        kind="audit_programme",
        proof=proof,
        contributors=contributors(programme),
        record_revision=programme.revision,
        request_ref=request_ref,
    )
    ProgrammeApproval.objects.create(programme=programme, number=revision, sign_off_id=sign_off.pk)
    first = list(
        live_items(programme).filter(approved_in__isnull=True).values_list("pk", flat=True)
    )
    ProgrammeItem.objects.filter(pk__in=first).update(approved_in=revision)
    status = programme.status
    programme.approved_revision, programme.status = revision, ProgrammeStatus.APPROVED
    _save(programme, changed=False)
    _event(
        signer,
        "audit_programme.approved",
        programme,
        before={"status": status, "approved_revision": revision - 1},
        after={
            "status": programme.status,
            "approved_revision": revision,
            "items_first_approved": sorted(first),
            **services.sign_off_payload(sign_off),
        },
    )
    return programme
