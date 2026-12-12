"""Changes to CAPAs (corrective and preventive actions), their plans, their links to
nonconformances, a nonconformance's CAPA decision and the laboratory's CAPA lists.

Every change runs in one transaction that holds the acting account first (accounts.acting), then
the module's switch (core.modules.lock_enabled), then locks the CAPA, compares the revision the
page showed, decides who may make the change from the CAPA and the accounts as they stand under
those locks, writes the change and its audit event (values before and after) and advances the
CAPA's revision. A change to an action or a link advances it too, so one revision guards
everything its page shows. A change that touches a nonconformance locks the CAPA first and the
nonconformance after it, advances the nonconformance's revision and records it in its history.

Who does what (docs/product.md "Corrective and preventive action"): every staff role reads every
CAPA. A supervisor opens a CAPA, or the owner of an open nonconformance opens one from it; a
supervisor chooses the owner. The owner or a supervisor works an open CAPA: its details, the
investigation, the plan, its links to nonconformances and its status. An action's own person may
also mark it done and ask for more time. The owner or a supervisor verifies a done action, unless
it is their own action or they marked it done, and a supervisor other than whoever asked grants or
refuses more time. A supervisor approves the plan with a sign-off (core.signoffs), the password
entered again; a supervisor who is not the owner closes the CAPA with a sign-off over the CAPA as
closed, and a supervisor reopens it with a reason, its signed closings kept (CapaClosing).
Supervisors keep the laboratory's risk levels and root-cause methods.

The plan. Actions are added while the CAPA is Open, Investigating or Implementing; each waits for
approval ("planned") until a supervisor approves the plan, which opens them. Adding, changing or
removing an action of an approved plan marks the plan changed: a changed action waits for approval
again, a removed one is kept with the reason, and the next approval lists both. Each approval is a
new revision (PlanApproval), signed with what the plan holds at that moment.

Doing the plan. An open action is marked done with what was done, then verified by someone else:
verified, or not verified with the reason, which returns it to Open for its person. More time is
asked for with a reason and a new date (CapaActionExtension); granting it moves the due date
without a new approval, and the date before it stays on the extension. A request still waiting
when its action stops being open (done, changed or removed) lapses. The CAPA moves to
Effectiveness check, and closes, only once every action of its plan is verified or removed.

The effectiveness check. The plan plans it: what will be checked and the first day it can be
done, approved and signed with the plan; a change to it is a change to the plan. A plan is sent
for approval, and approved, only with its check planned. Once every action is verified or removed
the CAPA moves to Effectiveness check, and from that day its owner or a supervisor records the
check: effective, which lets it close, or not effective, which returns it to Implementing for a
new revision of its plan, whose next check is planned after the day of the one that failed. Every
check is kept (CapaCheck).

Evidence. Files and records in other systems that show an action was done are added to an open
action, or one marked done and waiting for verification, by whoever may mark it done; a linked
record is removed by the same people with a reason, and a supervisor withdraws a file with a reason
at any time. Each is a change to the CAPA: it locks the CAPA, then the action, and advances the
CAPA's revision, so a verification drawn before evidence changed is refused as stale.
"""

import hashlib
import json

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.utils import timezone

from accounts.acting import acting_change
from accounts.roles import require_staff
from attachments import scanning
from attachments.services import check_batch
from core import history, signoffs
from core.audit import record_event, snapshot
from core.models import SignOffMeaning
from core.modules import lock_enabled
from core.signing import signing_attempt
from desk.permissions import is_supervisor
from links.services import quality_reference
from locations.quality import UNCHANGED, active_laboratory, resolve_laboratory

from . import capa_selectors, recurrence
from . import services as nc_services
from .models import (
    CAPA_PREFIX,
    PLAN_EDITABLE_STATUSES,
    Capa,
    CapaAction,
    CapaActionExtension,
    CapaActionKind,
    CapaActionState,
    CapaCheck,
    CapaClosing,
    CapaDecision,
    CapaDecisionSignature,
    CapaEffectiveness,
    CapaEvidenceFile,
    CapaEvidenceFileBlob,
    CapaEvidenceLink,
    CapaLink,
    CapaOrigin,
    CapaSettings,
    CapaStatus,
    ExtensionState,
    Nonconformance,
    NonconformanceCapaDecision,
    PlanApproval,
    Status,
)
from .signing import (
    PASSWORD_CHANGED,
    SIGNED_CHANGED,
    contributors,
    day,
    facts_digest,
    held_signer,
    hold_links,
    hold_people,
    laboratory_fact,
    moment,
    person,
)

MODULE = "nonconformance"
SIGNED_RECORD = "nonconformance.capa"
STALE = "This CAPA changed after you opened it. Reload it and review the latest details."
CLOSED = "This CAPA is closed. A supervisor can reopen it."
WORK = "The owner or a supervisor works this CAPA."
OPENER = "A supervisor opens a CAPA."
FROM_NC = "The owner of this nonconformance or a supervisor opens a CAPA from it."
APPROVER = "A supervisor approves a CAPA's plan."
CLOSER = "A supervisor closes a CAPA."
SETTINGS_KEEPER = "Supervisors keep the CAPA lists."
SETTINGS_STALE = "The CAPA lists changed after you opened this page. Reload it and review them."
PLAN_WAITING = "The plan is waiting for approval. Return it for changes first."
PLAN_FROZEN = "Move it back to Implementing to change the plan."
FINISHER = "Its own person, the CAPA's owner or a supervisor marks it done."
ASKER = "Its own person, the CAPA's owner or a supervisor asks for more time."
VERIFIER = "The CAPA's owner or a supervisor verifies an action."
DECIDER = "A supervisor grants or refuses more time."
NOT_DONE = "Only an action marked done is verified."
NOT_OPEN = "Only an open action is given more time."
WAITING = "More time for this action is already waiting for a decision."
DECIDED = "This request for more time is already decided, or it lapsed."
EVIDENCE_ADDER = "Its own person, the CAPA's owner or a supervisor adds or removes its evidence."
EVIDENCE_WITHDRAWER = "A supervisor withdraws an evidence file."
NOT_EVIDENCED = (
    "Evidence is added to an open action, or to one marked done and waiting for verification."
)
EVIDENCE_LINKED = "This record is already linked to this action."
EVIDENCE_CHANGED = (
    "The evidence shown on this form changed after it was opened, such as a linked record's label "
    "or its system's name. Read it again before you verify."
)
EVIDENCE_GONE = "This record is no longer linked to this action."
CHECK_NOT_PLANNED = (
    "Plan the effectiveness check first: what will be checked and the day from which it can be "
    "done."
)
BACK_TO_IMPLEMENTING = (
    "An action was not verified: it is worked again before the effectiveness check."
)
TEXT_LIMIT = 4000
LIST_LIMIT = 30  # entries in each of the laboratory's lists
ENTRY_LIMIT = 80  # characters in an entry


# ------------------------------------------------------------------------------ who


def can_work(user, capa):
    """The owner or a supervisor works a CAPA."""
    return bool(capa.owner_id and user.pk == capa.owner_id) or is_supervisor(user)


def can_finish_action(user, capa, action):
    return action.owner_id == user.pk or can_work(user, capa)


# Asking for more time: whoever may mark the action done.
can_ask_extension = can_finish_action
# Adding evidence, and removing a linked record from it: whoever may mark the action done.
can_add_evidence = can_finish_action
EVIDENCE_STATES = (CapaActionState.OPEN, CapaActionState.DONE)


def evidence_refusal(capa, action):
    """Why evidence cannot be added to `action`, or a linked record removed from it, now, or "":
    the CAPA is open and the action is open or marked done and waiting for verification."""
    if capa.status == CapaStatus.CLOSED:
        return CLOSED
    if action.state not in EVIDENCE_STATES:
        return NOT_EVIDENCED
    return ""


def verify_refusal(user, capa, action):
    """Why `user`, who works the CAPA, may not verify `action` now, or "": it is marked done, and
    it is neither their own action nor one they marked done."""
    if capa.status == CapaStatus.CLOSED:
        return CLOSED
    if action.state != CapaActionState.DONE:
        return NOT_DONE
    if user.pk == action.owner_id:
        return "It is your own action: someone else verifies it."
    if user.pk == action.finished_by_id:
        return "You marked it done: someone else verifies it."
    return ""


def ask_refusal(capa, action, waiting):
    """Why more time cannot be asked for `action` now, or "". `waiting` is whether a request of
    it waits for a decision, from the same reading."""
    if capa.status == CapaStatus.CLOSED:
        return CLOSED
    if action.state != CapaActionState.OPEN:
        return NOT_OPEN
    if waiting:
        return WAITING
    return ""


def decide_refusal(user, capa, extension):
    """Why `user`, a supervisor, may not decide `extension` now, or ""."""
    if capa.status == CapaStatus.CLOSED:
        return CLOSED
    if extension.state != ExtensionState.ASKED:
        return DECIDED
    if user.pk == extension.asked_by_id:
        return "You asked for it: another supervisor decides."
    if user.pk == extension.action.owner_id:
        return "It is your own action: another supervisor decides."
    return ""


def can_open_from(user, nc):
    """Who opens a CAPA from a nonconformance: its owner or a supervisor."""
    return nc_services.can_work(user, nc)


# Passed for `failed` when the caller has not read it: the refusal reads it (in the caller's
# reading or under its lock).
READ = object()


def latest_failure(capa):
    """The CAPA's latest check when it found the plan not effective, or None: the next check is
    planned on a later day than it, whichever revisions were approved since. None for a CAPA not
    saved yet."""
    if capa.pk is None:
        return None
    latest = CapaCheck.objects.filter(capa=capa).order_by("-number").first()
    if latest is None or latest.result != CapaEffectiveness.NOT_EFFECTIVE:
        return None
    return latest


def failed_check(capa):
    """The check that found the CAPA's current approved revision not effective, or None: its
    latest check, when that is not effective and of the revision approved now. Until a new revision
    is approved, the CAPA does not move to Effectiveness check again."""
    latest = latest_failure(capa)
    return latest if latest is not None and latest.plan_revision == capa.approved_revision else None


def check_day(check):
    """The laboratory date a check was recorded on."""
    return timezone.localdate(check.checked_at)


def _failed(capa, failed):
    return failed_check(capa) if failed is READ else failed


def _not_effective(failed):
    return f"Check {failed.number} found revision {failed.plan_revision} of the plan not effective"


def check_plan_refusal(capa, failure=READ):
    """Why the plan's effectiveness check is not ready for an approval, or "": planned, and after
    a check that found the plan not effective (`failure`, latest_failure: by default read now),
    planned on a later day than that check, whichever revisions were approved since."""
    if not capa.check_plan or capa.check_from is None:
        return CHECK_NOT_PLANNED
    failure = latest_failure(capa) if failure is READ else failure
    if failure is not None and capa.check_from <= check_day(failure):
        return (
            f"{_not_effective(failure)} on {check_day(failure).isoformat()}: plan the next "
            "effectiveness check on a later day first."
        )
    return ""


def plan_refusal(capa):
    """Why the plan cannot change in the CAPA's status, or ""."""
    if capa.status == CapaStatus.CLOSED:
        return CLOSED
    if capa.status == CapaStatus.PLAN_APPROVAL:
        return PLAN_WAITING
    if capa.status not in PLAN_EDITABLE_STATUSES:
        return PLAN_FROZEN
    return ""


def submit_refusal(capa, live_actions, failure=READ):
    """Why the plan cannot be sent for approval now, or "". `live_actions` is the number of its
    actions that are not removed, and `failure` its latest check when that found the plan not
    effective (latest_failure; by default read now), from the same reading as `capa`."""
    if capa.status == CapaStatus.CLOSED:
        return CLOSED
    if capa.status == CapaStatus.PLAN_APPROVAL:
        return "The plan is already waiting for approval."
    if capa.status not in PLAN_EDITABLE_STATUSES:
        return PLAN_FROZEN
    if not capa.root_cause:
        return "Record the root cause, or for a preventive action the potential cause, first."
    if not live_actions:
        return "Add at least one action to the plan first."
    if refusal := check_plan_refusal(capa, failure):
        return refusal
    if capa.approved_revision and not capa.plan_changed:
        return f"The plan has not changed since revision {capa.approved_revision} was approved."
    return ""


def approve_refusal(user, capa, live_actions, failure=READ):
    """Why `user` may not approve the plan now, or "". `live_actions` is the number of its
    actions that are not removed, and `failure` as for submit_refusal, from the same reading as
    `capa`: the conditions of sending it for approval hold again (its investigation can still
    change while it waits, and a plan sent before checks were planned has none)."""
    if capa.status != CapaStatus.PLAN_APPROVAL:
        return "Only a plan sent for approval is approved."
    if not is_supervisor(user):
        return APPROVER
    if not capa.root_cause:
        return "Its root cause is no longer recorded: return the plan to record it."
    if not live_actions:
        return "Its plan has no actions: return it to add them."
    if not capa.check_plan or capa.check_from is None:
        return "Its effectiveness check is not planned: return the plan to plan it."
    if check_plan_refusal(capa, failure):
        return (
            "Its next effectiveness check is not after the check that found the plan not "
            "effective: return the plan to plan it on a later day."
        )
    return ""


def effectiveness_refusal(capa, unfinished, unverified, failed=READ):
    """Why the CAPA cannot move to Effectiveness check now, or "". `unfinished` is the number of
    its actions planned or open, `unverified` of those done and not verified yet, and `failed` the
    check that found its approved revision not effective (failed_check), from the same reading."""
    if capa.status != CapaStatus.IMPLEMENTING:
        return "Only a CAPA in Implementing moves to Effectiveness check."
    if capa.plan_changed:
        return "The plan has changes that are not approved yet."
    if failed := _failed(capa, failed):
        return f"{_not_effective(failed)}: change the plan and have it approved first."
    if unfinished:
        return "Finish its open actions first, or remove them from the plan."
    if unverified:
        return "Its done actions are verified first."
    return ""


def check_refusal(capa, unfinished, unverified, failed=READ, today=None):
    """Why the effectiveness check cannot be recorded now, or "": in Effectiveness check, with
    every action verified or removed (an action done before verification existed is verified
    first), from the day its plan planned the check (a laboratory date; `today` by default the
    laboratory's date now). A check found not effective before checks returned the CAPA to
    Implementing is not followed by another of the same revision. Counts and `failed` as for
    `effectiveness_refusal`."""
    if capa.status == CapaStatus.CLOSED:
        return CLOSED
    if capa.status != CapaStatus.EFFECTIVENESS_CHECK:
        return "Move it to Effectiveness check before recording the check."
    if unfinished:
        return "Finish its open actions first, or remove them from the plan."
    if unverified:
        return "Its done actions are verified first."
    if failed := _failed(capa, failed):
        return f"{_not_effective(failed)}: move it back to Implementing and change the plan."
    today = today or timezone.localdate()
    if capa.check_from is not None and today < capa.check_from:
        return f"The check can be done from {capa.check_from.isoformat()}."
    return ""


def close_refusal(user, capa, unfinished, unverified):
    """Why `user` may not close `capa` now, or "" when they may. `unfinished` is the number of its
    actions planned or open, `unverified` of those done and not verified yet, from the same reading
    as `capa`."""
    if capa.status == CapaStatus.CLOSED:
        return CLOSED
    if not is_supervisor(user):
        return CLOSER
    if capa.owner_id is None:
        return "Choose its owner first."
    if user.pk == capa.owner_id:
        return "You own this CAPA, so another supervisor closes it."
    if capa.status != CapaStatus.EFFECTIVENESS_CHECK:
        return "Move it to Effectiveness check first."
    if unfinished or capa.plan_changed:
        return "Its plan has actions that are not finished or not approved."
    if unverified:
        return "Its plan has done actions that are not verified yet."
    if capa.effectiveness != CapaEffectiveness.EFFECTIVE:
        return "Record an effectiveness check that found it effective first."
    return ""


def reopen_refusal(user, capa):
    if capa.status != CapaStatus.CLOSED:
        return "This CAPA is not closed."
    if not is_supervisor(user):
        return "A supervisor reopens a CAPA."
    return ""


# Status moves made with the Change status form; the plan's approval, the effectiveness check's
# result and closing have their own changes.
STATUS_MOVES = {
    CapaStatus.OPEN: (CapaStatus.INVESTIGATING,),
    CapaStatus.INVESTIGATING: (CapaStatus.OPEN,),
    CapaStatus.IMPLEMENTING: (CapaStatus.EFFECTIVENESS_CHECK,),
    CapaStatus.EFFECTIVENESS_CHECK: (CapaStatus.IMPLEMENTING,),
}


def status_choices(capa):
    return STATUS_MOVES.get(capa.status, ())


# ------------------------------------------------------------------------------ helpers

_text = nc_services._text
_reason = nc_services._reason
_staff_account = nc_services._staff_account
_current_actor = nc_services._current_actor
_save = nc_services._save


def _choice(value, choices, field, message):
    if value not in choices.values:
        raise ValidationError({field: message})
    return value


def _recheck(actor, allowed, message):
    actor = _current_actor(actor)
    if not allowed(actor):
        raise PermissionDenied(message)
    return actor


def _lock(actor, capa, expected_revision):
    """(CAPA, actor): the CAPA locked for a change and the acting account read after the lock,
    once the module, the account and the revision are checked."""
    require_staff(actor)
    lock_enabled(MODULE)
    locked = Capa.objects.select_for_update().filter(pk=getattr(capa, "pk", capa)).first()
    if locked is None:
        raise Http404("No such CAPA.")
    actor = _current_actor(actor)
    if expected_revision is None or locked.revision != expected_revision:
        raise ValidationError(STALE)
    history.track("capa", locked)
    return locked, actor


def _work(actor, capa, expected_revision):
    """(CAPA, actor) for the owner's or a supervisor's change to an open CAPA."""
    locked, actor = _lock(actor, capa, expected_revision)
    if locked.status == CapaStatus.CLOSED:
        raise ValidationError(CLOSED)
    if not can_work(actor, locked):
        raise PermissionDenied(WORK)
    return locked, actor


def _audit(actor, action, obj, before, reason=""):
    record_event(
        actor=actor, action=action, obj=obj, before=before, after=snapshot(obj), reason=reason
    )


def _count(capa, *states):
    return CapaAction.objects.filter(capa=capa, state__in=states).count()


def unfinished_count(capa):
    return _count(capa, CapaActionState.PLANNED, CapaActionState.OPEN)


def unverified_count(capa):
    return _count(capa, CapaActionState.DONE)


def live_count(capa):
    """The plan's actions that are not removed."""
    return CapaAction.objects.filter(capa=capa).exclude(state=CapaActionState.REMOVED).count()


# ------------------------------------------------------------------------------ the CAPA


def _details(title, problem, origin):
    return {
        "title": _text(title, "title", "A title", 160),
        "problem": _text(problem, "problem", "The problem statement"),
        "origin": _choice(origin, CapaOrigin, "origin", "Choose what it was opened for."),
    }


def _create(actor, *, owner, laboratory=None, **details):
    capa = Capa.objects.create(
        **details, owner=owner, raised_by=actor, laboratory=resolve_laboratory(laboratory)
    )
    capa.number = f"{CAPA_PREFIX}{capa.pk:06d}"
    history.track("capa", capa, created=True)
    capa.save(update_fields=["number"])
    record_event(actor=actor, action="capa.raised", obj=capa, after=snapshot(capa))
    return capa


def _owner(actor, owner):
    """The owner a supervisor chose, as it stands now (an active staff account), and the acting
    account read again after that lock."""
    if not is_supervisor(actor):
        raise PermissionDenied("A supervisor chooses the owner.")
    owner = _staff_account(owner, "owner", "the owner")
    actor = _recheck(actor, is_supervisor, "A supervisor chooses the owner.")
    return owner, actor


@acting_change
@history.change
def raise_capa(*, actor, title, problem, origin, owner=None, laboratory=None):
    """Open a CAPA on its own (a supervisor): for a trend, a complaint, a problem that has not
    happened yet, or nonconformances linked afterwards."""
    require_staff(actor)
    lock_enabled(MODULE)
    actor = _current_actor(actor)
    if not is_supervisor(actor):
        raise PermissionDenied(OPENER)
    details = _details(title, problem, origin)
    if owner is not None:
        owner, actor = _owner(actor, owner)
    return _create(actor, owner=owner, laboratory=laboratory, **details)


def _decision_row(nc, lock=True):
    rows = NonconformanceCapaDecision.objects.filter(nonconformance=nc)
    if lock:
        rows = rows.select_for_update()
    return rows.first()


def _decision_payload(row):
    if row is None or not row.decision:
        return {"capa_decision": ""}
    return {"capa_decision": row.decision}


def _set_needed(actor, nc):
    """A nonconformance linked to a CAPA while it is open records that a CAPA is needed (in place
    of "no CAPA needed" or no decision). Returns True when that changed its decision."""
    row = _decision_row(nc)
    if row is not None and row.decision == CapaDecision.NEEDED:
        return False
    before = _decision_payload(row)
    if row is None:
        row = NonconformanceCapaDecision(nonconformance=nc)
    row.decision, row.note = CapaDecision.NEEDED, ""
    row.decided_by, row.decided_at = actor, timezone.now()
    row.save()
    record_event(
        actor=actor,
        action="nonconformance.capa_decision_recorded",
        obj=nc,
        before=before,
        after={"capa_decision": row.decision},
    )
    return True


def _link(actor, capa, nc):
    if CapaLink.objects.filter(capa=capa, nonconformance=nc, removed_at__isnull=True).exists():
        raise ValidationError({"number": "This nonconformance is already linked to this CAPA."})
    link = CapaLink(capa=capa, nonconformance=nc, added_by=actor)
    try:
        with transaction.atomic():
            link.save()
    except IntegrityError as error:
        raise ValidationError(
            {"number": "This nonconformance is already linked to this CAPA."}
        ) from error
    payload = {"capa_link_id": link.pk, "nonconformance_id": nc.pk, "capa_id": capa.pk}
    record_event(actor=actor, action="capa.nonconformance_linked", obj=capa, after=payload)
    record_event(actor=actor, action="nonconformance.capa_linked", obj=nc, after=payload)
    if nc.status != Status.CLOSED:
        _set_needed(actor, nc)
    nc_services._save(nc)
    return link


@acting_change
@history.change(propagate_reason=True)
def open_from_nonconformance(
    *, actor, nc, expected_revision, title, problem, owner=None, reason="", laboratory=UNCHANGED
):
    """Open a CAPA from an open nonconformance (its owner or a supervisor), linked to it; the
    nonconformance records that a CAPA is needed. Only a supervisor chooses the owner here."""
    nc, actor = nc_services._lock(actor, nc, expected_revision)
    if nc.status == Status.CLOSED:
        raise ValidationError(nc_services.CLOSED)
    if not can_open_from(actor, nc):
        raise PermissionDenied(FROM_NC)
    details = _details(title, problem, CapaOrigin.NONCONFORMANCE)
    if owner is not None:
        owner, actor = _owner(actor, owner)
    actor = _recheck(actor, lambda current: can_open_from(current, nc), FROM_NC)
    if laboratory is UNCHANGED:
        laboratory = active_laboratory(nc)
    capa = _create(actor, owner=owner, laboratory=laboratory, **details)
    _link(actor, capa, nc)
    return capa


@acting_change
@history.change(propagate_reason=True)
def update_details(
    *, actor, capa, expected_revision, title, problem, origin, reason, laboratory=UNCHANGED
):
    capa, actor = _work(actor, capa, expected_revision)
    details = _details(title, problem, origin)
    reason = _reason(reason)
    details["laboratory"] = resolve_laboratory(laboratory, current_id=capa.laboratory_id)
    before = snapshot(capa)
    for name, value in details.items():
        setattr(capa, name, value)
    if snapshot(capa) == before:
        raise ValidationError("Change at least one detail before saving.")
    _save(capa)
    _audit(actor, "capa.updated", capa, before, reason)
    return capa


@acting_change
@history.change(propagate_reason=True)
def set_owner(*, actor, capa, expected_revision, owner, reason=""):
    """Choose or change the owner (a supervisor). The watches' lock is held first, so a record
    being marked as a possible recurrence of this CAPA tells the owner who stands until it
    commits (recurrence._owner_to_tell)."""
    require_staff(actor)
    lock_enabled(MODULE)
    recurrence.hold_watches(exclusive=True)
    capa, actor = _lock(actor, capa, expected_revision)
    if capa.status == CapaStatus.CLOSED:
        raise ValidationError(CLOSED)
    owner, actor = _owner(actor, owner)
    if owner.pk == capa.owner_id:
        raise ValidationError({"owner": "This person already owns it."})
    before = {"owner": capa.owner_id}
    capa.owner = owner
    _save(capa)
    record_event(
        actor=actor,
        action="capa.owner_changed",
        obj=capa,
        before=before,
        after={"owner": owner.pk},
        reason=_reason(reason),
    )
    return capa


def _listed(value, current, entries, field, label):
    """A value chosen from one of the laboratory's lists: one of its entries now, or the value the
    CAPA already holds (kept as written when the list changed since)."""
    value = (value or "").strip()
    if value and value != current and value not in entries:
        raise ValidationError(
            {field: f"Choose a {label} from the laboratory's list as it stands now."}
        )
    return value


@acting_change
@history.change(propagate_reason=True)
def record_investigation(
    *,
    actor,
    capa,
    expected_revision,
    extent,
    risk_level,
    risk_reasoning,
    root_cause,
    root_cause_method,
    reason="",
):
    """The extent (what else may be affected and what was checked), the risk on the laboratory's
    own scale with the reasoning, and the root cause with the method used to find it."""
    capa, actor = _work(actor, capa, expected_revision)
    lists = current_settings(lock=True)
    before = snapshot(capa)
    capa.extent = _text(extent, "extent", "The extent", required=False)
    capa.risk_level = _listed(
        risk_level, capa.risk_level, lists.risk_levels, "risk_level", "risk level"
    )
    capa.risk_reasoning = _text(risk_reasoning, "risk_reasoning", "The reasoning", required=False)
    capa.root_cause = _text(root_cause, "root_cause", "The root cause", required=False)
    capa.root_cause_method = _listed(
        root_cause_method,
        capa.root_cause_method,
        lists.root_cause_methods,
        "root_cause_method",
        "method",
    )
    if snapshot(capa) == before:
        raise ValidationError("Change at least one detail before saving.")
    _save(capa)
    _audit(actor, "capa.investigation_recorded", capa, before)
    return capa


@acting_change
@history.change(propagate_reason=True)
def change_status(*, actor, capa, expected_revision, status, reason=""):
    """Move a CAPA between Open and Investigating, or between Implementing and Effectiveness check.
    Sending the plan for approval, approving it, returning it, closing and reopening have their
    own changes. Leaving Effectiveness check clears its check, which the history keeps."""
    capa, actor = _work(actor, capa, expected_revision)
    if status not in status_choices(capa):
        raise ValidationError({"status": "This CAPA cannot move to that status from its own."})
    if status == CapaStatus.EFFECTIVENESS_CHECK:
        refusal = effectiveness_refusal(
            capa, unfinished_count(capa), unverified_count(capa), failed_check(capa)
        )
        if refusal:
            raise ValidationError({"status": refusal})
    before = snapshot(capa)
    if capa.status == CapaStatus.EFFECTIVENESS_CHECK:
        _clear_effectiveness(capa)
    _save(capa, status=status)
    _audit(actor, "capa.status_changed", capa, before, _reason(reason))
    return capa


def _clear_effectiveness(capa):
    capa.effectiveness, capa.effectiveness_note = "", ""
    capa.effectiveness_checked_by, capa.effectiveness_checked_at = None, None


@acting_change
@history.change(reason_field="note", propagate_reason=True)
def record_effectiveness(*, actor, capa, expected_revision, result, note):
    """The effectiveness check, in Effectiveness check with every action verified or removed, from
    the day the plan planned it: effective or not effective, with what was checked and what it
    showed, kept as a CapaCheck. Effective is the check of this round, which lets a supervisor close
    the CAPA. Not effective returns the CAPA to Implementing: its plan is changed, with its next
    check planned on a later day, and approved as a new revision before it moves on."""
    capa, actor = _work(actor, capa, expected_revision)
    refusal = check_refusal(
        capa,
        unfinished_count(capa),
        unverified_count(capa),
        failed_check(capa),
        timezone.localdate(),
    )
    if refusal:
        raise ValidationError(refusal)
    result = _choice(result, CapaEffectiveness, "result", "Choose the result of the check.")
    note = _text(note, "note", "What was checked")
    before = snapshot(capa)
    now = timezone.now()
    check = CapaCheck.objects.create(
        capa=capa,
        number=CapaCheck.objects.filter(capa=capa).count() + 1,
        plan_revision=capa.approved_revision,
        planned=capa.check_plan,
        planned_from=capa.check_from,
        result=result,
        note=note,
        checked_by=actor,
        checked_at=now,
    )
    if result == CapaEffectiveness.EFFECTIVE:
        capa.effectiveness, capa.effectiveness_note = result, note
        capa.effectiveness_checked_by, capa.effectiveness_checked_at = actor, now
        _save(capa)
    else:
        _clear_effectiveness(capa)
        _save(capa, status=CapaStatus.IMPLEMENTING)
    record_event(
        actor=actor,
        action="capa.effectiveness_recorded",
        obj=capa,
        before=before,
        after={**snapshot(capa), "check": check.number, "result": result},
    )
    return capa


def closing_facts(capa):
    """What closing `capa` signs, besides the closing note: the CAPA and its investigation, the
    approved revision of its plan, every action with what was done and its verification (a
    removed one with the reason), its granted extensions and its evidence (its files, withdrawn
    ones marked, with their checksums, and the records linked to it now), the effectiveness
    check, the check its plan planned, the checks recorded before it, the nonconformances linked
    now, the recurrence watch the closing starts (recurrence.watch_facts) and the closing's
    number. `capa` as read under its lock
    (close) or in the closing page's reading. The CAPA and the people it names are read again
    here, never from a relation an earlier reading cached, so a name read after
    signing.hold_people is the name as held."""
    capa = Capa.objects.select_related("laboratory", "owner", "effectiveness_checked_by").get(
        pk=capa.pk
    )
    granted = {}
    for extension in CapaActionExtension.objects.filter(
        action__capa=capa, state=ExtensionState.GRANTED
    ).order_by("asked_at", "pk"):
        times, first = granted.get(extension.action_id, (0, None))
        granted[extension.action_id] = (times + 1, first or extension.due_on_before)
    files, records = {}, {}
    for row in CapaEvidenceFile.objects.filter(action__capa=capa).order_by("added_at", "pk"):
        files.setdefault(row.action_id, []).append(
            {
                "id": row.pk,
                "description": row.description,
                "name": row.original_name,
                "size": row.size,
                "sha256": row.sha256,
                "withdrawn": row.withdrawn_at is not None,
            }
        )
    for row in (
        CapaEvidenceLink.objects.filter(action__capa=capa, removed_at__isnull=True)
        .select_related("link", "link__system")
        .order_by("added_at", "pk")
    ):
        records.setdefault(row.action_id, []).append(
            {
                "system": row.link.system.name,
                "record_type": row.link.get_record_type_display(),
                "scheme": row.link.identifier_scheme,
                "identifier": row.link.identifier,
                "label": row.link.display_label,
            }
        )
    actions = []
    for action in capa.actions.select_related(
        "owner", "finished_by", "verified_by", "removed_by"
    ).order_by("due_on", "pk"):
        times, first = granted.get(action.pk, (0, None))
        item = {
            "id": action.pk,
            "kind": action.get_kind_display(),
            "description": action.description,
            "person": person(action.owner),
            "due_on": day(action.due_on),
            "extended": {"times": times, "first_due_on": day(first)} if times else None,
            "done_when": action.done_when,
            "state": action.get_state_display(),
            "done": None,
            "verified": None,
            "removed": None,
            "evidence": {
                "files": files.get(action.pk, []),
                "records": records.get(action.pk, []),
            },
        }
        if action.state == CapaActionState.REMOVED:
            item["removed"] = {
                "by": person(action.removed_by),
                "at": moment(action.removed_at),
                "reason": action.removal_reason,
            }
        elif action.finished_at:
            item["done"] = {
                "by": person(action.finished_by),
                "at": moment(action.finished_at),
                "note": action.finish_note,
            }
            if action.verified_at:
                item["verified"] = {
                    "by": person(action.verified_by),
                    "at": moment(action.verified_at),
                    "note": action.verification_note,
                }
        actions.append(item)
    links = (
        CapaLink.objects.filter(capa=capa, removed_at__isnull=True)
        .select_related("nonconformance")
        .order_by("added_at", "pk")
    )
    # The checks recorded before the one this closing signs (the CAPA's effectiveness columns are
    # the latest check, when they hold one).
    checks = list(CapaCheck.objects.filter(capa=capa).select_related("checked_by"))
    earlier = checks[:-1] if capa.effectiveness and checks else checks
    return {
        "capa": {
            "id": capa.pk,
            "laboratory": laboratory_fact(capa),
            "number": capa.number,
            "title": capa.title,
            "problem": capa.problem,
            "origin": capa.get_origin_display(),
            "owner": person(capa.owner),
            "raised_at": moment(capa.raised_at),
            "extent": capa.extent,
            "risk_level": capa.risk_level,
            "risk_reasoning": capa.risk_reasoning,
            "root_cause": capa.root_cause,
            "root_cause_method": capa.root_cause_method,
            "approved_revision": capa.approved_revision,
        },
        "actions": actions,
        "effectiveness": {
            "result": capa.get_effectiveness_display() if capa.effectiveness else "",
            "note": capa.effectiveness_note,
            "by": person(capa.effectiveness_checked_by),
            "at": moment(capa.effectiveness_checked_at),
        },
        "planned_check": {"what": capa.check_plan, "from": day(capa.check_from)},
        "earlier_checks": [
            {
                "number": row.number,
                "plan_revision": row.plan_revision,
                "result": row.get_result_display(),
                "note": row.note,
                "by": person(row.checked_by),
                "at": moment(row.checked_at),
            }
            for row in earlier
        ],
        "nonconformances": [
            {
                "id": link.nonconformance_id,
                "number": link.nonconformance.number,
                "title": link.nonconformance.title,
                "status": link.nonconformance.get_status_display(),
                # The area and source a recurrence watch starting with this closing watches for.
                "area": link.nonconformance.area,
                "source": link.nonconformance.get_source_display(),
            }
            for link in links
        ],
        "recurrence_watch": recurrence.watch_facts(capa),
        "closing": {"number": CapaClosing.objects.filter(capa=capa).count() + 1},
    }


@signing_attempt
@acting_change
@history.change(reason_field="note", propagate_reason=True)
def close(
    *,
    actor,
    capa,
    expected_revision,
    note,
    proof=None,
    password_hash=None,
    shown_digest=None,
    request_ref="",
):
    """Close the CAPA, signed by `actor`: a supervisor who is not its owner, in Effectiveness check
    with every action verified or removed, an approved plan and a check that found it effective.
    The closing is a sign-off (meaning Approved) of closing_facts and the closing note, kept as a
    CapaClosing. The caller checked the password entered at signing; `password_hash` is the stored
    hash that check accepted, and the account as held must still have it. `shown_digest` is
    signing.facts_digest of the facts the page showed: the closing is refused when what it would
    sign differs. The closing starts the recurrence watch it signs (recurrence.start_watch): the
    watches' lock is held first, so the period cannot change and no nonconformance is raised while
    it signs."""
    require_staff(actor)
    lock_enabled(MODULE)
    recurrence.hold_watches(exclusive=True)
    capa, signer = _lock(actor, capa, expected_revision)
    if not is_supervisor(signer):
        raise PermissionDenied(CLOSER)
    if password_hash is not None and signer.password != password_hash:
        raise ValidationError({"confirm_password": PASSWORD_CHANGED})
    if refusal := close_refusal(signer, capa, unfinished_count(capa), unverified_count(capa)):
        raise ValidationError(refusal)
    note = _text(note, "note", "A closing note")
    # Every change to an action, an extension or a link locks the CAPA first, so what is read here
    # is what is signed. The nonconformances linked to it are locked too, after the CAPA as every
    # change touching both locks them, so none changes (or closes, signing this CAPA's status)
    # while this closing reads and signs it.
    nc_services.lock_linked_nonconformances(capa)
    # The people it names and the signer are held too, and both read again under that hold, so a
    # name signed is the person's name until this commits.
    resolve_laboratory(UNCHANGED, current_id=capa.laboratory_id)
    hold_people(closing_facts(capa), signer)
    signer = held_signer(signer)
    if password_hash is not None and signer.password != password_hash:
        raise ValidationError({"confirm_password": PASSWORD_CHANGED})
    # The records its actions' evidence links, and their systems, are held the same way: a new
    # label or system name waits for the signature. Which records are linked cannot change while
    # the CAPA is locked.
    hold_links(
        CapaEvidenceLink.objects.filter(action__capa=capa, removed_at__isnull=True).values_list(
            "link_id", flat=True
        )
    )
    facts = closing_facts(capa)
    if shown_digest is not None and facts_digest(facts, signer) != shown_digest:
        raise ValidationError(SIGNED_CHANGED)
    number = facts["closing"]["number"]
    sign_off = signoffs.sign(
        signer=signer,
        kind="capa_closing",
        contributors=contributors(capa, "capa_closing"),
        record_revision=capa.revision,
        proof=proof,
        meaning=SignOffMeaning.APPROVED,
        record_type=SIGNED_RECORD,
        record_id=capa.pk,
        facts={**facts, "closing": {"number": number, "note": note}},
        request_ref=request_ref,
    )
    closing = CapaClosing.objects.create(capa=capa, number=number, sign_off_id=sign_off.pk)
    before = snapshot(capa)
    capa.closed_at, capa.closed_by = sign_off.signed_at, signer
    capa.closure_note = note
    _save(capa, status=CapaStatus.CLOSED)
    record_event(
        actor=signer,
        action="capa.closed",
        obj=capa,
        before=before,
        after={**snapshot(capa), **nc_services.sign_off_payload(sign_off, number)},
    )
    recurrence.start_watch(capa=capa, closing=closing, started_at=sign_off.signed_at, actor=signer)
    return capa


@acting_change
@history.change(propagate_reason=True)
def reopen(*, actor, capa, expected_revision, reason):
    """Reopen a closed CAPA with a reason (a supervisor). It returns to Implementing, or to
    Investigating when its plan was never approved; its closing and effectiveness check are
    cleared from the record and kept in its history, and its signed closings stay
    (CapaClosing). Its recurrence watch still in force ends (the watches' lock held first)."""
    require_staff(actor)
    lock_enabled(MODULE)
    recurrence.hold_watches(exclusive=True)
    capa, actor = _lock(actor, capa, expected_revision)
    if not is_supervisor(actor):
        raise PermissionDenied("A supervisor reopens a CAPA.")
    if refusal := reopen_refusal(actor, capa):
        raise ValidationError(refusal)
    reason = _reason(reason)
    before = snapshot(capa)
    # Ended, and who ended it named, before the CAPA leaves Closed (migration 0010's trigger ends a
    # watch still running then, naming nobody).
    recurrence.end_watch(capa=capa, actor=actor, at=timezone.now())
    status = CapaStatus.IMPLEMENTING if capa.approved_revision else CapaStatus.INVESTIGATING
    capa.closed_at, capa.closed_by, capa.closure_note = None, None, ""
    _clear_effectiveness(capa)
    _save(capa, status=status)
    _audit(actor, "capa.reopened", capa, before, reason)
    return capa


# ------------------------------------------------------------------------------ the plan


def _plan(actor, capa, expected_revision):
    """(CAPA, actor) for a change to the plan: the owner or a supervisor, in a status in which the
    plan changes."""
    capa, actor = _work(actor, capa, expected_revision)
    if refusal := plan_refusal(capa):
        raise ValidationError(refusal)
    return capa, actor


def _action_values(kind, description, owner, due_on, done_when, *, check_date=True):
    errors = {}
    if kind not in CapaActionKind.values:
        errors["kind"] = "Choose what kind of action it is."
    for field, value, label, limit in (
        ("description", description, "The action", 2000),
        ("done_when", done_when, "What will show it is done", 1000),
    ):
        try:
            _text(value, field, label, limit)
        except ValidationError as error:
            errors.update(error.message_dict)
    if due_on is None:
        errors["due_on"] = "Enter a due date."
    elif check_date and due_on < timezone.localdate():
        errors["due_on"] = "Choose today or a later date."
    if owner is None:
        errors["owner"] = "Choose who does it."
    if errors:
        raise ValidationError(errors)
    return {
        "kind": kind,
        "description": description.strip(),
        "done_when": done_when.strip(),
        "due_on": due_on,
        "owner": _staff_account(owner, "owner", "the person who does it"),
    }


def _locked_action(capa, action):
    locked = (
        CapaAction.objects.select_for_update()
        .filter(pk=getattr(action, "pk", action), capa=capa)
        .first()
    )
    if locked is None:
        raise Http404("No such action.")
    return locked


def _plan_changed(capa):
    """A change to the plan, recorded by the action's own event: the plan waits for a new
    approval, and the CAPA's revision advances."""
    capa.plan_changed = True
    _save(capa)


def _action_event(actor, action, name, before=None, reason=""):
    record_event(
        actor=actor,
        action=name,
        obj=action,
        before=before,
        after=snapshot(action),
        reason=reason,
    )


@acting_change
@history.change(propagate_reason=True)
def plan_check(*, actor, capa, expected_revision, check_plan, check_from, reason=""):
    """Plan the effectiveness check, or change it (the owner or a supervisor, while the plan can
    change): what will be checked and the first day it can be done, today or later when the day
    is new, and after a check that found the plan not effective (the latest check), later than
    that check, whichever revisions were approved since. A change to a plan with an approved
    revision needs a reason and waits for the next approval, as a change to an action does."""
    capa, actor = _plan(actor, capa, expected_revision)
    errors = {}
    try:
        # Its line breaks written one way, as its form sends them, before its length is counted.
        check_plan = _text(
            nc_services.one_way(check_plan), "check_plan", "What will be checked", 2000
        )
    except ValidationError as error:
        errors.update(error.message_dict)
    failure = latest_failure(capa)
    if check_from is None:
        errors["check_from"] = "Enter the day from which the check can be done."
    elif check_from != capa.check_from and check_from < timezone.localdate():
        errors["check_from"] = "Choose today or a later day."
    elif failure is not None and check_from <= check_day(failure):
        errors["check_from"] = (
            f"Choose a day after {check_day(failure).isoformat()}, when check {failure.number} "
            "found the plan not effective."
        )
    if errors:
        raise ValidationError(errors)
    reason = _reason(reason)
    before = snapshot(capa)
    capa.check_plan = nc_services.kept_text(check_plan, capa.check_plan)
    capa.check_from = check_from
    if snapshot(capa) == before:
        raise ValidationError("Change at least one detail before saving.")
    if capa.approved_revision:
        capa.plan_changed = True
    _save(capa)
    _audit(actor, "capa.check_planned", capa, before, reason)
    return capa


@acting_change
@history.change(propagate_reason=True)
def add_action(
    *, actor, capa, expected_revision, kind, description, owner, due_on, done_when, reason=""
):
    """Add an action to the plan. It waits for the plan's approval before it opens."""
    capa, actor = _plan(actor, capa, expected_revision)
    values = _action_values(kind, description, owner, due_on, done_when)
    actor = _recheck(actor, lambda current: can_work(current, capa), WORK)
    action = CapaAction.objects.create(capa=capa, created_by=actor, **values)
    _action_event(actor, action, "capa_action.added")
    _plan_changed(capa)
    return action


@acting_change
@history.change(propagate_reason=True)
def update_action(
    *, actor, capa, expected_revision, action, kind, description, owner, due_on, done_when, reason
):
    """Change an action that is waiting for approval or open. A change to an approved action
    needs a reason, and the action waits for the plan's next approval before it is worked on
    again. A due date already past may stay as it is; a new one is today or later."""
    capa, actor = _plan(actor, capa, expected_revision)
    action = _locked_action(capa, action)
    if action.state not in (CapaActionState.PLANNED, CapaActionState.OPEN):
        raise ValidationError("Only an action waiting for approval or open changes.")
    values = _action_values(
        kind, description, owner, due_on, done_when, check_date=due_on != action.due_on
    )
    reason = _reason(reason)
    actor = _recheck(actor, lambda current: can_work(current, capa), WORK)
    before = snapshot(action)
    for name, value in values.items():
        if name in ("description", "done_when"):
            value = nc_services.kept_text(value, getattr(action, name))
        setattr(action, name, value)
    if snapshot(action) == before:
        raise ValidationError("Change at least one detail before saving.")
    action.state, action.approved_in = CapaActionState.PLANNED, None
    action.save()
    _action_event(actor, action, "capa_action.updated", before, reason)
    _lapse(actor, action)
    _plan_changed(capa)
    return action


@acting_change
@history.change(propagate_reason=True)
def remove_action(*, actor, capa, expected_revision, action, reason):
    """Take an action that is waiting for approval or open out of the plan, with a reason. It is
    kept, marked removed; removing an approved action is a change the next approval lists."""
    capa, actor = _plan(actor, capa, expected_revision)
    action = _locked_action(capa, action)
    if action.state not in (CapaActionState.PLANNED, CapaActionState.OPEN):
        raise ValidationError("Only an action waiting for approval or open is removed.")
    reason = _reason(reason)
    actor = _recheck(actor, lambda current: can_work(current, capa), WORK)
    before = snapshot(action)
    action.state = CapaActionState.REMOVED
    action.removed_by, action.removed_at, action.removal_reason = actor, timezone.now(), reason
    action.removed_after = capa.approved_revision
    action.save()
    _action_event(actor, action, "capa_action.removed", before, reason)
    _lapse(actor, action)
    _plan_changed(capa)
    return action


@acting_change
@history.change(reason_field="note", propagate_reason=True)
def finish_action(*, actor, capa, expected_revision, action, note):
    """Mark an open action done, with what was done and what shows it: its own person, the CAPA's
    owner or a supervisor, while the CAPA is Implementing or its changed plan waits for approval.
    It then waits for someone else to verify it; a request for more time still waiting lapses."""
    capa, actor = _lock(actor, capa, expected_revision)
    if capa.status == CapaStatus.CLOSED:
        raise ValidationError(CLOSED)
    action = _locked_action(capa, action)
    actor = _current_actor(actor)
    if not can_finish_action(actor, capa, action):
        raise PermissionDenied(FINISHER)
    if action.state != CapaActionState.OPEN:
        raise ValidationError("Only an open action is marked done.")
    before = snapshot(action)
    action.state = CapaActionState.DONE
    action.finished_by, action.finished_at = actor, timezone.now()
    action.finish_note = _text(note, "note", "What was done", 2000)
    action.save()
    _action_event(actor, action, "capa_action.done", before)
    _lapse(actor, action)
    _save(capa)
    return action


class VerificationResult:
    VERIFIED = "verified"
    NOT_VERIFIED = "not_verified"
    values = (VERIFIED, NOT_VERIFIED)


def evidence_digest(action):
    """A checksum of `action`'s evidence as the Verify form shows it (evidence_digest_of the
    files and records read now). Adding or removing evidence advances the CAPA's revision, but a
    linked record's label or its system's name changes without it: the form carries the checksum
    of what it drew, and verify_action refuses a verification whose evidence differs."""
    files = CapaEvidenceFile.objects.filter(action=action).order_by("added_at", "pk")
    records = (
        CapaEvidenceLink.objects.filter(action=action, removed_at__isnull=True)
        .select_related("link", "link__system")
        .order_by("added_at", "pk")
    )
    return evidence_digest_of(files, records)


def evidence_facts(files, records):
    return {
        "files": [
            {
                "id": row.pk,
                "name": row.original_name,
                "description": row.description,
                "size": row.size,
                "sha256": row.sha256,
                "withdrawn": row.withdrawn_at is not None,
            }
            for row in files
        ],
        "records": [
            {
                "id": row.pk,
                "system": row.link.system.name,
                "record_type": row.link.get_record_type_display(),
                "scheme": row.link.identifier_scheme,
                "identifier": row.link.identifier,
                "label": row.link.display_label,
            }
            for row in records
        ],
    }


def evidence_checksum(evidence):
    content = json.dumps(evidence, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()


def evidence_digest_of(files, records):
    return evidence_checksum(evidence_facts(files, records))


def verification_facts(capa, action, files, records):
    evidence = evidence_facts(files, records)
    return {
        "capa": {
            "id": capa.pk,
            "number": capa.number,
            "title": capa.title,
            "laboratory": laboratory_fact(capa),
        },
        "action": {
            "id": action.pk,
            "description": action.description,
            "kind": action.get_kind_display(),
            "person": person(action.owner),
            "due_on": day(action.due_on),
            "done_when": action.done_when,
            "done": {
                "by": person(action.finished_by),
                "at": moment(action.finished_at),
                "note": action.finish_note,
            },
        },
        "evidence": evidence,
        "evidence_digest": evidence_checksum(evidence),
    }


@signing_attempt
@acting_change
@history.change(reason_field="note", propagate_reason=True)
def verify_action(
    *,
    actor,
    capa,
    expected_revision,
    action,
    result,
    note="",
    shown_evidence=None,
    shown_digest=None,
    proof=None,
    request_ref="",
):
    """Verify a done action (the CAPA's owner or a supervisor, who is neither the action's person
    nor whoever marked it done), refused when `shown_evidence` (evidence_digest of what the form
    showed; None from callers without a form) no longer matches: verified, with what was checked
    or not verified, with the reason, which returns it to Open for its person to
    finish again; the action then shows the reason and what was done as it was marked
    (returned_finish_note). A CAPA in Effectiveness check
    (one that got there with actions done before verification existed) goes back to Implementing
    on a return, and its effectiveness check is cleared: the reworked action is checked again."""
    capa, actor = _lock(actor, capa, expected_revision)
    if capa.status == CapaStatus.CLOSED:
        raise ValidationError(CLOSED)
    action = _locked_action(capa, action)
    if not can_work(actor, capa):
        raise PermissionDenied(VERIFIER)
    if refusal := verify_refusal(actor, capa, action):
        raise ValidationError(refusal)
    _choice(result, VerificationResult, "result", "Choose whether it is verified.")
    verified = result == VerificationResult.VERIFIED
    note = _text(
        note,
        "note",
        "What was checked" if verified else "Why it is not verified",
        2000,
        required=True,
    )
    hold_people({"owner": person(action.owner), "finisher": person(action.finished_by)}, actor)
    actor = held_signer(actor)
    hold_links(
        CapaEvidenceLink.objects.filter(action=action, removed_at__isnull=True).values_list(
            "link_id", flat=True
        )
    )
    action = CapaAction.objects.select_related("owner", "finished_by").get(pk=action.pk)
    capa.laboratory = resolve_laboratory(UNCHANGED, current_id=capa.laboratory_id)
    facts = verification_facts(
        capa,
        action,
        capa_selectors.evidence_files(capa).filter(action=action),
        capa_selectors.evidence_links(capa).filter(action=action),
    )
    if shown_evidence is not None and facts["evidence_digest"] != shown_evidence:
        raise ValidationError(EVIDENCE_CHANGED)
    if shown_digest is not None and facts_digest(facts, actor) != shown_digest:
        raise ValidationError(SIGNED_CHANGED)
    sign_off = signoffs.sign(
        signer=actor,
        kind="capa_verification",
        contributors=contributors(action, "capa_verification"),
        record_revision=capa.revision,
        proof=proof,
        meaning=SignOffMeaning.VERIFIED if verified else SignOffMeaning.REJECTED,
        record_type=action._meta.label_lower,
        record_id=action.pk,
        facts={**facts, "result": result, "note": note},
        request_ref=request_ref,
    )
    CapaDecisionSignature.objects.create(
        capa=capa, action=action, revision=capa.revision, sign_off=sign_off
    )
    before = snapshot(action)
    if verified:
        action.state = CapaActionState.VERIFIED
        action.verified_by, action.verified_at = actor, sign_off.signed_at
        action.verification_note = note
    else:
        action.returned_finish_note = action.finish_note
        action.state = CapaActionState.OPEN
        action.finished_by, action.finished_at, action.finish_note = None, None, ""
        action.returned_by, action.returned_at = actor, sign_off.signed_at
        action.return_reason = note
    action.save()
    record_event(
        actor=actor,
        obj=action,
        before=before,
        action="capa_action.verified" if verified else "capa_action.not_verified",
        after={**snapshot(action), "sign_off": sign_off.pk, "meaning": sign_off.meaning},
        reason=note,
    )
    if not verified and capa.status == CapaStatus.EFFECTIVENESS_CHECK:
        capa_before = snapshot(capa)
        _clear_effectiveness(capa)
        _save(capa, status=CapaStatus.IMPLEMENTING)
        _audit(actor, "capa.status_changed", capa, capa_before, BACK_TO_IMPLEMENTING)
    else:
        _save(capa)
    return action


def _waiting(action):
    """The request for more time of `action` waiting for a decision, locked, or None. Every change
    to an extension locks the CAPA first, so it stays as read until the change commits."""
    return (
        CapaActionExtension.objects.select_for_update()
        .filter(action=action, state=ExtensionState.ASKED)
        .first()
    )


def _extension_payload(row):
    """What an action's history keeps of a request for more time: its id, where it stands and the
    two dates (never its reason or note, which the event's reason holds)."""
    return {
        "extension_id": row.pk,
        "extension": row.state,
        "asked_due_on": row.due_on_before.isoformat(),
        "new_due_on": row.new_due_on.isoformat(),
    }


def _lapse(actor, action):
    """A request for more time still waiting when `action` stops being open lapses: no decision
    can apply to it any more. Recorded on the action's history with whose change made it lapse."""
    row = _waiting(action)
    if row is None:
        return
    before = _extension_payload(row)
    row.state = ExtensionState.LAPSED
    row.decided_by, row.decided_at = actor, timezone.now()
    row.save(update_fields=["state", "decided_by", "decided_at"])
    record_event(
        actor=actor,
        action="capa_action.extension_lapsed",
        obj=action,
        before=before,
        after=_extension_payload(row),
    )


@acting_change
@history.change(propagate_reason=True)
def ask_extension(*, actor, capa, expected_revision, action, new_due_on, reason):
    """Ask for more time for an open action of an approved plan, with a reason and a new due date
    later than its due date and not in the past (its person, the CAPA's owner or a supervisor). It
    waits for a supervisor other than whoever asked; one request waits at a time."""
    capa, actor = _lock(actor, capa, expected_revision)
    if capa.status == CapaStatus.CLOSED:
        raise ValidationError(CLOSED)
    action = _locked_action(capa, action)
    if not can_ask_extension(actor, capa, action):
        raise PermissionDenied(ASKER)
    if refusal := ask_refusal(capa, action, _waiting(action) is not None):
        raise ValidationError(refusal)
    errors = {}
    if new_due_on is None:
        errors["new_due_on"] = "Enter the new due date."
    elif new_due_on <= action.due_on:
        errors["new_due_on"] = f"Choose a date after its due date, {action.due_on.isoformat()}."
    elif new_due_on < timezone.localdate():
        errors["new_due_on"] = "Choose today or a later date."
    try:
        reason = _reason(reason)
    except ValidationError as error:
        errors.update(error.message_dict)
    if errors:
        raise ValidationError(errors)
    row = CapaActionExtension.objects.create(
        action=action,
        due_on_before=action.due_on,
        new_due_on=new_due_on,
        reason=reason,
        asked_by=actor,
    )
    record_event(
        actor=actor,
        action="capa_action.extension_asked",
        obj=action,
        after=_extension_payload(row),
        reason=reason,
    )
    _save(capa)
    return row


class ExtensionDecision:
    GRANTED = ExtensionState.GRANTED
    REFUSED = ExtensionState.REFUSED
    values = (GRANTED, REFUSED)


@acting_change
@history.change(reason_field="note", propagate_reason=True)
def decide_extension(*, actor, capa, expected_revision, extension, decision, note=""):
    """Grant or refuse a request for more time (a supervisor other than whoever asked). Granting
    moves the action's due date to the date asked for, which must not have passed; refusing needs
    the reason. The request keeps the due date before it, so every extension stays counted."""
    capa, actor = _lock(actor, capa, expected_revision)
    if capa.status == CapaStatus.CLOSED:
        raise ValidationError(CLOSED)
    row = (
        CapaActionExtension.objects.select_for_update()
        .filter(pk=getattr(extension, "pk", extension), action__capa=capa)
        .first()
    )
    if row is None:
        raise Http404("No such request for more time.")
    action = row.action = _locked_action(capa, row.action_id)
    if not is_supervisor(actor):
        raise PermissionDenied(DECIDER)
    if refusal := decide_refusal(actor, capa, row):
        raise ValidationError(refusal)
    _choice(decision, ExtensionDecision, "decision", "Choose whether to grant it.")
    if decision == ExtensionDecision.GRANTED:
        note = _text(note, "note", "A note", 2000, required=False)
        if action.state != CapaActionState.OPEN:  # a request lapses when its action stops
            raise ValidationError(NOT_OPEN)
        if row.new_due_on < timezone.localdate():
            raise ValidationError(
                {"decision": "The date asked for has passed: refuse it, and ask again."}
            )
    else:
        note = _text(note, "note", "The reason for refusing", 2000)
    note = _text(note, "note", "A reason", 2000)
    before = _extension_payload(row)
    row.state = decision
    row.decided_by, row.decided_at, row.decision_note = actor, timezone.now(), note
    row.save(update_fields=["state", "decided_by", "decided_at", "decision_note"])
    if decision == ExtensionDecision.GRANTED:
        due_before = action.due_on.isoformat()
        action.due_on = row.new_due_on
        action.save(update_fields=["due_on"])
        record_event(
            actor=actor,
            action="capa_action.extension_granted",
            obj=action,
            before={**before, "due_on": due_before},
            after={**_extension_payload(row), "due_on": action.due_on.isoformat()},
            reason=note,
        )
    else:
        record_event(
            actor=actor,
            action="capa_action.extension_refused",
            obj=action,
            before=before,
            after=_extension_payload(row),
            reason=note,
        )
    _save(capa)
    return row


# ------------------------------------------------------------------------------ evidence

EVIDENCE_DESCRIPTION_LIMIT = 200


def _action_codes(action):
    """The action an evidence event is about, as its history names it: its kind and due date."""
    return {"kind": action.kind, "due_on": day(action.due_on)}


def _evidence_file_payload(evidence_file, action):
    """What the change history keeps of an evidence file: its id, size, type and checksum and its
    action's kind and due date, never its name, its description or its content."""
    return {
        "evidence_file_id": evidence_file.pk,
        "size": evidence_file.size,
        "content_type": evidence_file.content_type,
        "sha256": evidence_file.sha256,
        **_action_codes(action),
    }


def _evidence_link_payload(row, action):
    """What the change history keeps of an evidence record: ids and codes and its action's kind
    and due date, never its identifier or label (the link's own history, links.services, has
    those)."""
    return {
        "evidence_link_id": row.pk,
        "link": str(row.link_id),
        "record_type": row.link.record_type,
        **_action_codes(action),
    }


def _evidence(actor, capa, expected_revision, action):
    """(CAPA, action, actor) for adding evidence to an action, or removing a linked record from
    it: the CAPA locked, then the action, and the acting account read after both; whoever may
    mark it done, while evidence_refusal allows it."""
    capa, actor = _lock(actor, capa, expected_revision)
    if capa.status == CapaStatus.CLOSED:
        raise ValidationError(CLOSED)
    action, actor = _evidence_action(capa, actor, action)
    return capa, action, actor


def _evidence_action(capa, actor, action):
    """(action, actor): `action` of the locked, open `capa` locked, and the acting account read
    after it, for a change to its evidence."""
    action = _locked_action(capa, action)
    actor = _current_actor(actor)
    if not can_add_evidence(actor, capa, action):
        raise PermissionDenied(EVIDENCE_ADDER)
    if refusal := evidence_refusal(capa, action):
        raise ValidationError(refusal)
    return action, actor


@acting_change
@history.change(propagate_reason=True)
def add_evidence_files(*, actor, capa, expected_revision, action, description, files, reason=""):
    """Add one or more files to an action as evidence that it was done, with one description, in
    one change: its person, the CAPA's owner or a supervisor, while the action is open or waiting
    for verification. `files` are attachments.inspection.Inspected; their bytes are inspected
    again here under the limits in force, and the result is what is stored."""
    capa, action, actor = _evidence(actor, capa, expected_revision, action)
    description = _text(description, "description", "A description", EVIDENCE_DESCRIPTION_LIMIT)
    files = check_batch(files)
    if not files:
        raise ValidationError({"files": "Choose at least one file."})
    stored = []
    for item in files:
        evidence_file = CapaEvidenceFile.objects.create(
            action=action,
            description=description,
            original_name=item.name,
            extension=item.extension,
            content_type=item.content_type,
            size=item.size,
            sha256=item.sha256,
            added_by=actor,
        )
        CapaEvidenceFileBlob.objects.create(file=evidence_file, data=item.data)
        scanning.register(evidence_file)
        record_event(
            actor=actor,
            action="capa_action.evidence_added",
            obj=action,
            after=_evidence_file_payload(evidence_file, action),
        )
        stored.append(evidence_file)
    _save(capa)
    return stored


@acting_change
@history.change(propagate_reason=True)
def withdraw_evidence_file(*, actor, capa, expected_revision, evidence_file, reason):
    """A supervisor withdraws an evidence file, with a reason, whatever the state of its action
    or CAPA (a file that should not have been added, such as one that names a patient). It stays
    listed, labelled, with the reason; only a supervisor can still download it."""
    capa, actor = _lock(actor, capa, expected_revision)
    if not is_supervisor(actor):
        raise PermissionDenied(EVIDENCE_WITHDRAWER)
    locked = (
        CapaEvidenceFile.objects.select_for_update()
        .filter(pk=getattr(evidence_file, "pk", evidence_file), action__capa=capa)
        .select_related("action")
        .first()
    )
    if locked is None:
        raise Http404("No such file.")
    if locked.withdrawn_at is not None:
        raise ValidationError("This file was already withdrawn.")
    locked.withdrawn_at, locked.withdrawn_by = timezone.now(), actor
    locked.withdrawal_reason = _reason(reason)
    locked.save(update_fields=["withdrawn_at", "withdrawn_by", "withdrawal_reason"])
    record_event(
        actor=actor,
        action="capa_action.evidence_withdrawn",
        obj=locked.action,
        before={**_evidence_file_payload(locked, locked.action), "withdrawn": False},
        after={**_evidence_file_payload(locked, locked.action), "withdrawn": True},
        reason=locked.withdrawal_reason,
    )
    _save(capa)
    return locked


@acting_change
@history.change
def link_evidence_record(
    *,
    actor,
    capa,
    expected_revision,
    action,
    system,
    record_type,
    identifier,
    identifier_scheme="",
    display_label="",
    url="",
    reason="",
):
    """Link a record in one of the laboratory's other systems to an action as evidence that it
    was done (its person, the CAPA's owner or a supervisor, while the action is open or waiting
    for verification), reusing the link with the same system, record type, scheme and identifier,
    as a ticket's and a nonconformance's links do. Person-level records (patient, participant,
    donor) are refused."""
    capa, action, actor = _evidence(actor, capa, expected_revision, action)
    link, _created = quality_reference(
        actor,
        system=system,
        record_type=record_type,
        identifier=identifier,
        identifier_scheme=identifier_scheme,
        display_label=display_label,
        url=url,
    )
    actor = _recheck(actor, lambda current: can_add_evidence(current, capa, action), EVIDENCE_ADDER)
    if CapaEvidenceLink.objects.filter(action=action, link=link, removed_at__isnull=True).exists():
        raise ValidationError(EVIDENCE_LINKED)
    row = CapaEvidenceLink(action=action, link=link, added_by=actor)
    try:
        with transaction.atomic():
            row.save()
    except IntegrityError as error:
        raise ValidationError(EVIDENCE_LINKED) from error
    record_event(
        actor=actor,
        action="capa_action.record_linked",
        obj=action,
        after=_evidence_link_payload(row, action),
        reason=_reason(reason),
    )
    _save(capa)
    return row


@acting_change
@history.change(propagate_reason=True)
def unlink_evidence_record(*, actor, capa, expected_revision, evidence_link, reason):
    """Remove a linked record from an action's evidence, with a reason (its person, the CAPA's
    owner or a supervisor, while the action is open or waiting for verification). The row stays
    with who removed it and why."""
    capa, actor = _lock(actor, capa, expected_revision)
    if capa.status == CapaStatus.CLOSED:
        raise ValidationError(CLOSED)
    pk = getattr(evidence_link, "pk", evidence_link)
    # The action first, then the row, as adding one locks them; the row's action never changes.
    action_id = (
        CapaEvidenceLink.objects.filter(pk=pk, action__capa=capa)
        .values_list("action_id", flat=True)
        .first()
    )
    if action_id is None:
        raise Http404("No such linked record.")
    action, actor = _evidence_action(capa, actor, action_id)
    row = (
        CapaEvidenceLink.objects.select_for_update()
        .select_related("link")
        .filter(pk=pk, action=action, removed_at__isnull=True)
        .first()
    )
    if row is None:
        raise Http404("No such linked record.")
    reason = _reason(reason)
    row.removed_by, row.removed_at, row.removal_reason = actor, timezone.now(), reason
    row.save(update_fields=["removed_by", "removed_at", "removal_reason"])
    record_event(
        actor=actor,
        action="capa_action.record_unlinked",
        obj=action,
        before=_evidence_link_payload(row, action),
        reason=reason,
    )
    _save(capa)
    return row


@acting_change
@history.change(reason_field="note", propagate_reason=True)
def submit_plan(*, actor, capa, expected_revision, note=""):
    """Send the plan for approval (the owner or a supervisor): it then waits, unchanged, for a
    supervisor to approve it or return it."""
    capa, actor = _work(actor, capa, expected_revision)
    if refusal := submit_refusal(capa, live_count(capa), latest_failure(capa)):
        raise ValidationError(refusal)
    before = snapshot(capa)
    _save(capa, status=CapaStatus.PLAN_APPROVAL)
    _audit(actor, "capa.plan_submitted", capa, before, _text(note, "note", "A reason"))
    return capa


@acting_change
@history.change(propagate_reason=True)
def return_plan(*, actor, capa, expected_revision, reason):
    """Return a plan sent for approval, with a reason (the owner or a supervisor). The CAPA goes
    back to Implementing when an earlier revision is approved, otherwise to Investigating."""
    capa, actor = _work(actor, capa, expected_revision)
    if capa.status != CapaStatus.PLAN_APPROVAL:
        raise ValidationError("The plan is not waiting for approval.")
    reason = _reason(reason)
    before = snapshot(capa)
    status = CapaStatus.IMPLEMENTING if capa.approved_revision else CapaStatus.INVESTIGATING
    _save(capa, status=status)
    _audit(actor, "capa.plan_returned", capa, before, reason)
    return capa


_person = person


def signed_facts(capa, actions, revision):
    """What an approver signs: the CAPA and its plan as the page showed them, as revision
    `revision`. `actions` are its actions that are not removed, with those removed since the last
    approval listed apart; the plan's effectiveness check, what will be checked and from which
    day, is signed with them."""
    plan, removed = [], []
    for action in actions:
        if action.state == CapaActionState.REMOVED:
            # As the last approved revision signed it: a change made before the removal was
            # never approved.
            wording = getattr(action, "signed_description", action.description)
            removed.append({"id": action.pk, "description": wording})
            continue
        plan.append(
            {
                "id": action.pk,
                "kind": action.kind,
                "description": action.description,
                "person": _person(action.owner),
                "due_on": action.due_on.isoformat(),
                "done_when": action.done_when,
                "state": action.state,
            }
        )
    return {
        "capa": {
            "id": capa.pk,
            "laboratory": laboratory_fact(capa),
            "number": capa.number,
            "title": capa.title,
            "problem": capa.problem,
            "origin": capa.origin,
            "extent": capa.extent,
            "risk_level": capa.risk_level,
            "risk_reasoning": capa.risk_reasoning,
            "root_cause": capa.root_cause,
            "root_cause_method": capa.root_cause_method,
        },
        "plan_revision": revision,
        "actions": plan,
        "removed_since_last_approval": removed,
        "effectiveness_check": {"what": capa.check_plan, "from": day(capa.check_from)},
    }


def last_signed_actions(capa):
    """The actions the last approved revision signed, by id, as it signed them (none before the
    first approval)."""
    approval = PlanApproval.objects.filter(capa=capa).order_by("-number").first()
    sign_off = (
        signoffs.SignOff.objects.filter(pk=approval.sign_off_id).first() if approval else None
    )
    if approval is None or not capa_selectors.approval_holds(approval, sign_off, capa):
        return {}
    return {item.get("id"): item for item in signoffs.signed(sign_off)["record"].get("actions", [])}


def plan_actions(capa):
    """The actions an approval signs: every action not removed, and the actions the last approved
    revision held that have been removed since (none before the first approval), each of those
    with `signed_description`, its wording in that revision."""
    actions = list(capa.actions.select_related("owner").order_by("due_on", "pk"))
    removed = any(action.state == CapaActionState.REMOVED for action in actions)
    signed = last_signed_actions(capa) if removed else {}
    shown = []
    for action in actions:
        if action.state != CapaActionState.REMOVED:
            shown.append(action)
        elif action.pk in signed:
            action.signed_description = signed[action.pk].get("description", "")
            shown.append(action)
    return shown


def _sign_plan(capa, signer, shown_digest, proof, request_ref, *, reason=""):
    revision = capa.approved_revision + 1
    # Changes to the work hold the CAPA. A change of name on an account does not.
    capa.laboratory = resolve_laboratory(UNCHANGED, current_id=capa.laboratory_id)
    hold_people(signed_facts(capa, plan_actions(capa), revision), signer)
    signer = held_signer(signer)
    actions = plan_actions(capa)
    facts = signed_facts(capa, actions, revision)
    if shown_digest is not None and facts_digest(facts, signer) != shown_digest:
        raise ValidationError(SIGNED_CHANGED)
    if reason:
        facts["reason"] = reason
    sign_off = signoffs.sign(
        signer=signer,
        kind="capa_plan",
        contributors=contributors(capa, "capa_plan"),
        record_revision=capa.revision,
        proof=proof,
        meaning=SignOffMeaning.REJECTED if reason else SignOffMeaning.APPROVED,
        record_type=SIGNED_RECORD,
        record_id=capa.pk,
        facts=facts,
        request_ref=request_ref,
    )
    return sign_off, actions


@signing_attempt
@acting_change
@history.change(propagate_reason=True)
def reject_plan(
    *, actor, capa, expected_revision, reason, shown_digest=None, proof=None, request_ref=""
):
    """Supervisor rejection leaves approved_revision intact, even across repeated attempts."""
    capa, signer = _lock(actor, capa, expected_revision)
    if not is_supervisor(signer):
        raise PermissionDenied("A supervisor rejects a CAPA's plan.")
    if capa.status != CapaStatus.PLAN_APPROVAL:
        raise ValidationError("The plan is not waiting for approval.")
    reason = _text(reason, "note", "Reason")
    sign_off, _ = _sign_plan(capa, signer, shown_digest, proof, request_ref, reason=reason)
    CapaDecisionSignature.objects.create(capa=capa, revision=capa.revision, sign_off=sign_off)
    before = snapshot(capa)
    status = CapaStatus.IMPLEMENTING if capa.approved_revision else CapaStatus.INVESTIGATING
    _save(capa, status=status)
    record_event(
        actor=signer,
        action="capa.plan_rejected",
        obj=capa,
        reason=reason,
        before=before,
        after={**snapshot(capa), "sign_off": sign_off.pk, "meaning": sign_off.meaning},
    )
    return capa


@signing_attempt
@acting_change
@history.change(propagate_reason=True)
def approve_plan(
    *,
    actor,
    capa,
    expected_revision,
    proof=None,
    password_hash=None,
    shown_digest=None,
    request_ref="",
    reason="",
):
    """Approve the plan sent for approval, signed by `actor`, a supervisor: a new revision whose
    sign-off (meaning Approved) holds the CAPA's investigation and every action of the plan. Its
    actions waiting for approval open; the CAPA moves to Implementing. The caller checked the
    password entered at signing; `password_hash` is the stored hash that check accepted, and the
    account as held must still have it. `shown_digest` is facts_digest of the facts the page
    showed: the approval is refused when what it would sign differs."""
    capa, signer = _lock(actor, capa, expected_revision)
    if not is_supervisor(signer):
        raise PermissionDenied(APPROVER)
    if password_hash is not None and signer.password != password_hash:
        raise ValidationError({"confirm_password": PASSWORD_CHANGED})
    if refusal := approve_refusal(signer, capa, live_count(capa), latest_failure(capa)):
        raise ValidationError(refusal)
    _reason(reason)
    revision = capa.approved_revision + 1
    sign_off, actions = _sign_plan(capa, signer, shown_digest, proof, request_ref)
    PlanApproval.objects.create(capa=capa, number=revision, sign_off_id=sign_off.pk)
    planned = [action for action in actions if action.state == CapaActionState.PLANNED]
    before = snapshot(capa)
    capa.approved_revision, capa.plan_changed = revision, False
    _save(capa, status=CapaStatus.IMPLEMENTING)
    record_event(
        actor=signer,
        action="capa.plan_approved",
        obj=capa,
        before={key: before[key] for key in ("status", "approved_revision", "plan_changed")},
        after={
            "status": capa.status,
            "approved_revision": revision,
            "plan_changed": False,
            "actions_opened": [action.pk for action in planned],
            "sign_off": sign_off.pk,
            "meaning": sign_off.meaning,
            "signer_roles": sign_off.signer_roles,
            "signed_at": sign_off.signed_at.isoformat(),
            "checksum": sign_off.checksum,
        },
    )
    for action in planned:
        before = snapshot(action)
        action.state, action.approved_in = CapaActionState.OPEN, revision
        action.save(update_fields=["state", "approved_in"])
        _action_event(signer, action, "capa_action.opened", before)
    return capa


# ------------------------------------------------------------------------------ nonconformances


def _locked_nc(pk):
    locked = Nonconformance.objects.select_for_update().filter(pk=pk).first()
    if locked is None:
        raise Http404("No such nonconformance.")
    history.track("nc", locked)
    return locked


def _refuse_other_open(actor, nc, linking):
    """Linking a CAPA to an open nonconformance, or removing that link, changes its CAPA
    decision: also its owner's or a supervisor's work, read on the locked record. A closed one's
    decision does not change, so whoever works the CAPA links it or removes the link."""
    if nc.status == Status.CLOSED or nc_services.can_work(actor, nc):
        return
    if linking:
        raise ValidationError(
            {"number": f"{nc.number} is open: its owner or a supervisor links it to a CAPA."}
        )
    raise ValidationError(f"{nc.number} is open: its owner or a supervisor removes its CAPAs.")


@acting_change
@history.change(propagate_reason=True)
def link_nonconformance(*, actor, capa, expected_revision, nc, reason=""):
    """Link a nonconformance to an open CAPA (its owner or a supervisor), from the CAPA's page.
    The nonconformance may be closed (a trend links earlier records); an open one records that a
    CAPA is needed, so it also takes its owner or a supervisor. Both records' histories record it
    and both advance their revision."""
    capa, actor = _work(actor, capa, expected_revision)
    nc = _locked_nc(getattr(nc, "pk", nc))
    actor = _recheck(actor, lambda current: can_work(current, capa), WORK)
    _refuse_other_open(actor, nc, linking=True)
    link = _link(actor, capa, nc)
    _save(capa)
    return link


@acting_change
@history.change(propagate_reason=True)
def link_from_nonconformance(*, actor, nc, expected_revision, capa, reason=""):
    """From an open nonconformance's page (its owner or a supervisor): link it to a CAPA that is
    not closed; it records that a CAPA is needed. The CAPA is locked first, as every change that
    touches both does."""
    require_staff(actor)
    lock_enabled(MODULE)
    capa = Capa.objects.select_for_update().filter(pk=getattr(capa, "pk", capa)).first()
    nc, actor = nc_services._lock(actor, nc, expected_revision)
    if nc.status == Status.CLOSED:
        raise ValidationError(nc_services.CLOSED)
    if not nc_services.can_work(actor, nc):
        raise PermissionDenied(nc_services.WORK)
    if capa is None:
        raise ValidationError({"number": "No CAPA with that number."})
    if capa.status == CapaStatus.CLOSED:
        raise ValidationError({"number": f"{capa.number} is closed: a supervisor can reopen it."})
    history.track("capa", capa)
    link = _link(actor, capa, nc)
    _save(capa)
    return link


@acting_change
@history.change(propagate_reason=True)
def unlink_nonconformance(
    *, actor, capa, expected_revision, link, reason, expected_nc_revision=None
):
    """Remove a nonconformance from an open CAPA, with a reason (its owner or a supervisor; for an
    open nonconformance also its owner or a supervisor). The row stays with who removed it and
    why. An open nonconformance left with no CAPA loses its "CAPA needed" decision and records it
    again before it closes. `expected_nc_revision` is the nonconformance's revision the page
    showed."""
    capa, actor = _work(actor, capa, expected_revision)
    row = (
        CapaLink.objects.select_for_update()
        .filter(pk=getattr(link, "pk", link), capa=capa, removed_at__isnull=True)
        .first()
    )
    if row is None:
        raise Http404("No such linked nonconformance.")
    nc = _locked_nc(row.nonconformance_id)
    # What removing it does depends on the nonconformance (open or closed): a page that showed it
    # at another revision is refused.
    if expected_nc_revision is not None and nc.revision != expected_nc_revision:
        raise ValidationError(
            f"{nc.number} changed after you opened this page. Reload it and review the latest "
            "details."
        )
    actor = _recheck(actor, lambda current: can_work(current, capa), WORK)
    _refuse_other_open(actor, nc, linking=False)
    reason = _reason(reason)
    row.removed_by, row.removed_at, row.removal_reason = actor, timezone.now(), reason
    row.save(update_fields=["removed_by", "removed_at", "removal_reason"])
    payload = {"capa_link_id": row.pk, "nonconformance_id": nc.pk, "capa_id": capa.pk}
    record_event(
        actor=actor, action="capa.nonconformance_unlinked", obj=capa, before=payload, reason=reason
    )
    record_event(
        actor=actor, action="nonconformance.capa_unlinked", obj=nc, before=payload, reason=reason
    )
    if nc.status != Status.CLOSED:
        decision = _decision_row(nc)
        others = CapaLink.objects.filter(nonconformance=nc, removed_at__isnull=True).exists()
        if decision is not None and decision.decision == CapaDecision.NEEDED and not others:
            before = _decision_payload(decision)
            decision.decision, decision.note = "", ""
            decision.decided_by, decision.decided_at = None, None
            decision.save()
            record_event(
                actor=actor,
                action="nonconformance.capa_decision_cleared",
                obj=nc,
                before=before,
                after={"capa_decision": ""},
            )
    nc_services._save(nc)
    _save(capa)
    return row


@acting_change
@history.change(reason_field="note", propagate_reason=True)
def record_no_capa(*, actor, nc, expected_revision, note):
    """An open nonconformance records that no CAPA is needed, with the reason (its owner or a
    supervisor). Refused while a CAPA is linked to it: remove it from that CAPA first."""
    nc, actor = nc_services._work(actor, nc, expected_revision)
    note = _text(note, "note", "The reason no CAPA is needed", 2000)
    linked = (
        CapaLink.objects.filter(nonconformance=nc, removed_at__isnull=True)
        .select_related("capa")
        .first()
    )
    if linked is not None:
        raise ValidationError(
            f"It is linked to {linked.capa.number}: remove it from that CAPA first."
        )
    row = _decision_row(nc)
    before = _decision_payload(row)
    if row is not None and row.decision == CapaDecision.NOT_NEEDED and row.note == note:
        raise ValidationError("Change at least one detail before saving.")
    if row is None:
        row = NonconformanceCapaDecision(nonconformance=nc)
    row.decision, row.note = CapaDecision.NOT_NEEDED, note
    row.decided_by, row.decided_at = actor, timezone.now()
    row.save()
    nc_services._save(nc)
    record_event(
        actor=actor,
        action="nonconformance.capa_decision_recorded",
        obj=nc,
        before=before,
        after={"capa_decision": row.decision},
        reason=note,
    )
    return row


# ------------------------------------------------------------------------------ the lists


def current_settings(lock=False):
    """The laboratory's CAPA lists as they stand (an unsaved empty row at revision 1 when never
    saved, the revision the first save expects, as a record's revisions start at 1). With
    `lock`, held until the transaction ends, so a change to the lists waits for the change that
    checked a value against them."""
    rows = CapaSettings.objects.filter(pk=1)
    if lock:
        rows = rows.select_for_update(no_key=True)
    return rows.first() or CapaSettings(pk=1, revision=1)


def _entries(lines, field, label):
    entries, seen = [], set()
    for raw in (lines or "").splitlines():
        entry = " ".join(raw.split())
        if not entry:
            continue
        if len(entry) > ENTRY_LIMIT:
            raise ValidationError({field: f"Keep each {label} to {ENTRY_LIMIT} characters."})
        if entry.casefold() in seen:
            raise ValidationError({field: f"Each {label} is listed once: {entry}."})
        seen.add(entry.casefold())
        entries.append(entry)
    if len(entries) > LIST_LIMIT:
        raise ValidationError({field: f"List at most {LIST_LIMIT} entries."})
    return entries


KEEP = object()  # save_settings: the watch period as it stands


@acting_change
@history.change(propagate_reason=True)
def save_settings(
    *,
    actor,
    expected_revision,
    risk_levels,
    root_cause_methods,
    recurrence_watch_days=KEEP,
    reason="",
):
    """Save the laboratory's risk levels (lowest first) and root-cause methods, one per line, and
    the days a closed CAPA is watched for a recurrence (None: no watch) (a supervisor). A CAPA
    keeps the level and method it recorded, and a watch the period it began with, whatever the
    settings say later. The watches' lock is held first, so a closing signs the period as saved."""
    require_staff(actor)
    lock_enabled(MODULE)
    recurrence.hold_watches(exclusive=True)
    try:
        with transaction.atomic():
            _, created = CapaSettings.objects.get_or_create(pk=1, defaults={"revision": 1})
    except IntegrityError:  # created meanwhile by a concurrent first save
        created = False
    row = CapaSettings.objects.select_for_update().get(pk=1)
    actor = _current_actor(actor)
    if not is_supervisor(actor):
        raise PermissionDenied(SETTINGS_KEEPER)
    if expected_revision is None or row.revision != expected_revision:
        raise ValidationError(SETTINGS_STALE)
    levels = _entries(risk_levels, "risk_levels", "risk level")
    methods = _entries(root_cause_methods, "root_cause_methods", "method")
    days = (
        row.recurrence_watch_days
        if recurrence_watch_days is KEEP
        else recurrence.clean_days(recurrence_watch_days)
    )
    before = {
        "risk_levels": row.risk_levels,
        "root_cause_methods": row.root_cause_methods,
        "recurrence_watch_days": row.recurrence_watch_days,
    }
    after = {
        "risk_levels": levels,
        "root_cause_methods": methods,
        "recurrence_watch_days": days,
    }
    if before == after:
        raise ValidationError("Change at least one entry before saving.")
    history.track("capa-settings", row, created=created)
    row.risk_levels, row.root_cause_methods = levels, methods
    row.recurrence_watch_days = days
    row.updated_by, row.updated_at = actor, timezone.now()
    row.revision += 1
    row.save()
    record_event(actor=actor, action="capa.settings_changed", obj=row, before=before, after=after)
    return row
