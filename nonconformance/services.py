"""Changes to nonconformances, their actions, their linked tickets, linked records, links to
other nonconformances and files.

Every change runs in one transaction: it holds the module's switch (core.modules.lock_enabled),
locks the record, compares the revision the page showed, decides who may make the change from
the record and the accounts as they stand under that lock, writes the change and its audit event
(values before and after) and advances the record's revision. A change to an action, a linked
ticket, a linked record or a file advances the record's revision too, so one revision guards
everything its page shows. A ticket the record is opened from or linked to gets an event on its
timeline and a new revision of its own; a link between two nonconformances is recorded in both
histories and advances both revisions.

Who does what (docs/product.md "Nonconformance and corrective action"): every staff role raises
a record and reads every record. The owner or a supervisor works it. A supervisor chooses the
owner, and a supervisor who is not the owner closes it, with a signature (core.signoffs) over the
record as closed, the password entered again; a supervisor reopens it with a reason, and its
signed closings stay (NonconformanceClosing). An action's
assignee may also mark it done. The owner or a supervisor adds files to an open record; a
supervisor withdraws one, with a reason, also from a closed record. The owner or a supervisor of
an open record links and removes records in other systems and other nonconformances (which may be
closed).
"""

import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q, Value
from django.db.models.functions import Lower
from django.http import Http404
from django.utils import timezone

from accounts.acting import acting_change
from accounts.roles import ROLES, has_role, require_staff
from attachments import scanning
from attachments.services import check_batch
from client_notices import selectors as notices
from client_notices.models import Notice, Withdrawal, notice_number
from core import history, signoffs
from core.audit import record_event, snapshot
from core.ids import whole_number
from core.models import SignOffMeaning
from core.modules import lock_enabled
from core.signing import signing_attempt
from desk import services as desk_services
from desk.models import ComplaintReview, ServiceRequest
from desk.permissions import is_supervisor
from desk.selectors import locked_in_scope, staff_requests
from equipment import selectors as equipment_access
from equipment.models import NUMBER_PATTERN
from links.services import quality_reference
from locations.quality import UNCHANGED, resolve_laboratory

from .models import (
    ACTIVE_STATUSES,
    CLOSABLE_RESULTS,
    NUMBER_PREFIX,
    ActionStatus,
    Capa,
    CapaDecision,
    CapaLink,
    ClientNotice,
    CorrectiveAction,
    Effectiveness,
    EquipmentLink,
    ExternalLink,
    Impact,
    LinkRole,
    Nonconformance,
    NonconformanceCapaDecision,
    NonconformanceClosing,
    RecordFile,
    RecordFileBlob,
    Relation,
    RelationKind,
    Severity,
    Source,
    Status,
    TicketLink,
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
SIGNED_RECORD = "nonconformance.nonconformance"
STALE = "This nonconformance changed after you opened it. Reload it and review the latest details."
CLOSED = "This nonconformance is closed. A supervisor can reopen it."
OPEN_ACTIONS_REFUSAL = "Finish or cancel its open actions first."
TEXT_LIMIT = 4000


# Who may do what, from the record as the caller holds it. Services call these on the locked row.


def can_work(user, nc):
    """The owner or a supervisor works an open record: details, investigation, impact, status,
    actions and linked tickets."""
    return bool(nc.owner_id and user.pk == nc.owner_id) or is_supervisor(user)


def capa_decision_of(nc):
    """The record's decision on whether a CAPA is needed (models.CapaDecision), "" when none is
    recorded."""
    row = NonconformanceCapaDecision.objects.filter(nonconformance_id=nc.pk).first()
    return row.decision if row is not None else ""


def close_refusal(user, nc, open_actions, capa_decision=None):
    """Why `user` may not close `nc` now, or "" when they may. `open_actions` is the number of
    its actions still open and `capa_decision` its CAPA decision (read here when None), from the
    same reading as `nc`."""
    if nc.status == Status.CLOSED:
        return CLOSED
    if not is_supervisor(user):
        return "A supervisor closes a nonconformance."
    if nc.owner_id is not None and user.pk == nc.owner_id:
        return "You own this nonconformance, so another supervisor closes it."
    return closing_work_refusal(nc, open_actions, capa_decision)


def closing_work_refusal(nc, open_actions, capa_decision=None):
    """The first unmet record requirement for closing an open nonconformance."""
    if nc.owner_id is None:
        return "Choose its owner first."
    if nc.status != Status.VERIFICATION:
        return "Move it to Verification first."
    if not nc.impact:
        return "Record the decision on reported results first."
    if nc.impact == Impact.AFFECTED and not nc.client_notice:
        return "Record whether the client was told first."
    if open_actions:
        return OPEN_ACTIONS_REFUSAL
    if nc.effectiveness not in CLOSABLE_RESULTS:
        return "Record an effectiveness check that allows closing first."
    if capa_decision is None:
        capa_decision = capa_decision_of(nc)
    if not capa_decision:
        return "Record whether a CAPA is needed first."
    # The decision must fit the CAPAs linked now (read under the record's lock by close, which
    # every change to a link takes too).
    linked = CapaLink.objects.filter(nonconformance_id=nc.pk, removed_at__isnull=True).exists()
    if capa_decision == CapaDecision.NEEDED and not linked:
        return "It records that a CAPA is needed, but none is linked: record the decision again."
    if capa_decision == CapaDecision.NOT_NEEDED and linked:
        return "It records that no CAPA is needed, but a CAPA is linked: remove that link first."
    return ""


def reopen_refusal(user, nc):
    if nc.status != Status.CLOSED:
        return "This nonconformance is not closed."
    if not is_supervisor(user):
        return "A supervisor reopens a nonconformance."
    return ""


def can_finish_action(user, nc, action):
    return action.assignee_id == user.pk or can_work(user, nc)


# Helpers


def _text(value, field, label, limit=TEXT_LIMIT, required=True):
    value = (value or "").strip()
    if required and not value:
        raise ValidationError({field: f"{label} is required."})
    if len(value) > limit:
        raise ValidationError({field: f"{label} takes at most {limit} characters."})
    return value


def _choice(value, choices, field, message):
    if value not in choices.values:
        raise ValidationError({field: message})
    return value


def one_way(text):
    """`text` with its line breaks written as LF (a browser sends them as CR LF from a page and as
    LF from the form dialog)."""
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def kept_text(new, stored):
    """`stored` when `new` is the same text once line breaks are written one way (text saved
    before keeps the way it was sent), otherwise `new`: a field saved again unchanged stays as it
    was, and is not a change."""
    return stored if one_way(new) == one_way(stored) else new


def _reason(reason, required=True):
    return _text(reason, "reason", "A reason", required=required)


def _staff_account(user, field, label):
    """`user` as it stands now, locked: an active staff account with a staff role."""
    from accounts.models import User

    current = (
        User.objects.select_for_update(no_key=True)
        .filter(pk=getattr(user, "pk", None), is_active=True, client__isnull=True)
        .first()
    )
    if current is None or not has_role(current, *ROLES):
        raise ValidationError({field: f"Choose an active staff member as {label}."})
    return current


def _current_actor(actor):
    """The acting account as it stands now, read after the locks the change holds: an account
    deactivated, moved to the portal or left without a staff role since its page was drawn (or its
    request began) is refused. Every check of who may act uses this reading."""
    from accounts.models import User

    current = (
        User.objects.filter(pk=actor.pk, is_active=True, client__isnull=True).first()
        if getattr(actor, "pk", None)
        else None
    )
    if current is None or not has_role(current, *ROLES):
        raise PermissionDenied("Your account no longer has a staff role.")
    return current


WORK = "The owner or a supervisor works this nonconformance."


def _recheck(actor, allowed, message, ticket=None):
    """After a change's last lock (a person, an action, a ticket, the complaint record): the
    acting account read again and the rule applied to that reading, so an account deactivated or
    a role removed while the change waited for its locks is refused. With `ticket`, the ticket
    must still be one that reading may open (a team membership can end without its lock)."""
    actor = _current_actor(actor)
    if not allowed(actor):
        raise PermissionDenied(message)
    if ticket is not None and not staff_requests(actor).filter(pk=ticket.pk).exists():
        raise Http404("No such ticket.")
    return actor


def _lock(actor, nc, expected_revision):
    """(record, actor): the record locked for a change and the acting account read after the lock,
    once the module, the account and the revision are checked."""
    require_staff(actor)
    lock_enabled(MODULE)
    locked = Nonconformance.objects.select_for_update().filter(pk=nc.pk).first()
    if locked is None:
        raise Http404("No such nonconformance.")
    actor = _current_actor(actor)
    if expected_revision is None or locked.revision != expected_revision:
        raise ValidationError(STALE)
    history.track("nc", locked)
    return locked, actor


def _work(actor, nc, expected_revision):
    """(record, actor) for the owner's or a supervisor's change to an open record."""
    locked, actor = _lock(actor, nc, expected_revision)
    if locked.status == Status.CLOSED:
        raise ValidationError(CLOSED)
    if not can_work(actor, locked):
        raise PermissionDenied(WORK)
    return locked, actor


def _save(record, *, status=None):
    """Save one nonconformance or CAPA revision and any change of status together."""
    changed = status is not None and record.status != status
    if changed:
        record.status = status
    record.revision += 1
    record.save()
    if changed:
        from webhooks import quality

        quality.status_changed(record)


def _audit(actor, action, obj, before, reason=""):
    record_event(
        actor=actor, action=action, obj=obj, before=before, after=snapshot(obj), reason=reason
    )


def _locked_ticket(actor, request_id):
    """The ticket locked, if `actor` may read it now; 404 otherwise, saying nothing about it."""
    try:
        return locked_in_scope(staff_requests(actor), request_id)
    except ServiceRequest.DoesNotExist:
        raise Http404("No such ticket.") from None


def _ticket_event(actor, ticket, action, nc):
    desk_services.record_related_event(
        actor=actor,
        request=ticket,
        action=action,
        nonconformance_id=nc.pk,
        number=nc.number,
    )


def _link(actor, nc, ticket, reason=""):
    link = TicketLink(nonconformance=nc, request=ticket, added_by=actor)
    try:
        with transaction.atomic():
            link.save()
    except IntegrityError as error:
        raise ValidationError({"ticket": "This ticket is already linked."}) from error
    record_event(
        actor=actor,
        action="nonconformance.ticket_linked",
        reason=reason,
        obj=nc,
        after={"ticket_link_id": link.pk, "request_id": ticket.pk},
    )
    return link


# Raising a record


def _details(title, description, source, severity, area):
    return {
        "title": _text(title, "title", "A title", 160),
        "description": _text(description, "description", "What happened"),
        "source": _choice(source, Source, "source", "Choose where it came from."),
        "severity": _choice(severity, Severity, "severity", "Choose a severity."),
        "area": _text(area, "area", "The area", 80, required=False),
    }


def _create(actor, *, owner, source_request=None, containment="", laboratory=None, **details):
    """Write a new record and mark it as a possible recurrence of each CAPA whose recurrence
    watch is in force and watches for its area and source (nonconformance.recurrence). The caller
    holds the watches' lock, shared (_hold_watches), so a closing or reopening at the same moment
    comes wholly before or after the record."""
    from . import recurrence

    nc = Nonconformance.objects.create(
        **details,
        owner=owner,
        source_request=source_request,
        laboratory=resolve_laboratory(laboratory),
        containment=_text(containment, "containment", "Containment", required=False),
        raised_by=actor,
    )
    nc.number = f"{NUMBER_PREFIX}{nc.pk:06d}"
    history.track("nc", nc, created=True)
    nc.save(update_fields=["number"])
    record_event(actor=actor, action="nonconformance.raised", obj=nc, after=snapshot(nc))
    recurrence.mark(nc, actor)
    return nc


def _hold_watches():
    """Raising or correcting a record holds the recurrence watches' lock, shared, right after the
    module's switch and before any record or person it locks: a CAPA's closing holds it
    exclusively and then holds the people it names, so taking it after locking an owner could wait
    for each other."""
    from . import recurrence

    recurrence.hold_watches(exclusive=False)


@acting_change
@history.change
def raise_nonconformance(
    *,
    actor,
    title,
    description,
    source,
    severity,
    area="",
    owner=None,
    containment="",
    laboratory=None,
):
    """Raise a record (any staff role). Only a supervisor chooses its owner here; anyone else's
    record waits for one."""
    require_staff(actor)
    lock_enabled(MODULE)
    _hold_watches()
    actor = _current_actor(actor)
    details = _details(title, description, source, severity, area)
    if owner is not None:
        if not is_supervisor(actor):
            raise PermissionDenied("A supervisor chooses the owner.")
        owner = _staff_account(owner, "owner", "the owner")
        actor = _recheck(actor, is_supervisor, "A supervisor chooses the owner.")
    return _create(actor, owner=owner, containment=containment, laboratory=laboratory, **details)


@acting_change
@history.change
def open_from_complaint(
    *,
    actor,
    request,
    expected_revision,
    title,
    description,
    severity,
    area="",
    containment="",
    laboratory=None,
):
    """Open the nonconformance of a complaint from its complaint record: the person who records
    the complaint (its assignee or a supervisor) while the record can still change. The complaint
    keeps the record's number in place of a free-text reference, and the ticket is linked."""
    require_staff(actor)
    lock_enabled(MODULE)
    _hold_watches()
    ticket = _locked_ticket(actor, request.pk)
    actor = _current_actor(actor)
    if not staff_requests(actor).filter(pk=ticket.pk).exists():
        raise Http404("No such ticket.")
    if expected_revision is None or ticket.revision != expected_revision:
        raise ValidationError("This ticket changed. Reload it and review the latest entries.")
    if not ticket.is_complaint:
        raise ValidationError("This ticket is not a complaint.")
    if not (actor.pk == ticket.assignee_id or is_supervisor(actor)):
        raise PermissionDenied("The assignee or a supervisor records the complaint.")
    review = ComplaintReview.objects.select_for_update().filter(request=ticket).first()
    actor = _recheck(
        actor,
        lambda current: current.pk == ticket.assignee_id or is_supervisor(current),
        "The assignee or a supervisor records the complaint.",
        ticket=ticket,
    )
    if desk_services.review_counts(ticket, review):
        raise ValidationError(
            "This complaint has been reviewed; its record no longer changes. Raise a "
            "nonconformance and link the ticket instead."
        )
    existing = Nonconformance.objects.filter(source_request=ticket).first()
    if existing is not None:
        raise ValidationError(f"This complaint already has nonconformance {existing.number}.")
    details = _details(title, description, Source.COMPLAINT, severity, area)
    try:
        with transaction.atomic():
            nc = _create(
                actor,
                owner=None,
                source_request=ticket,
                containment=containment,
                laboratory=laboratory,
                **details,
            )
    except IntegrityError as error:  # a concurrent opening won the unique constraint
        raise ValidationError("This complaint already has a nonconformance.") from error
    _link(actor, nc, ticket)
    _ticket_event(actor, ticket, "nonconformance_opened", nc)
    return nc


# Working a record


@acting_change
@history.change(propagate_reason=True)
def update_details(
    *,
    actor,
    nc,
    expected_revision,
    title,
    description,
    source,
    severity,
    area="",
    reason,
    laboratory=UNCHANGED,
):
    """Correct an open record's details, with a reason. A new area or source that matches a
    recurrence watch in force when the record was raised marks it (nonconformance.recurrence)."""
    from . import recurrence

    require_staff(actor)
    lock_enabled(MODULE)
    _hold_watches()  # before the record's lock: a correction may mark it (_create)
    nc, actor = _work(actor, nc, expected_revision)
    details = _details(title, description, source, severity, area)
    reason = _reason(reason)  # a correction records why (AGENTS.md)
    details["laboratory"] = resolve_laboratory(laboratory, current_id=nc.laboratory_id)
    before = snapshot(nc)
    classified = (nc.area, nc.source)
    for name, value in details.items():
        setattr(nc, name, value)
    if snapshot(nc) == before:
        raise ValidationError("Change at least one detail before saving.")
    _save(nc)
    _audit(actor, "nonconformance.updated", nc, before, reason)
    if (nc.area, nc.source) != classified:
        recurrence.mark(nc, actor)
    return nc


@acting_change
@history.change(propagate_reason=True)
def set_owner(*, actor, nc, expected_revision, owner, reason=""):
    """Choose or change the owner (a supervisor)."""
    nc, actor = _lock(actor, nc, expected_revision)
    if nc.status == Status.CLOSED:
        raise ValidationError(CLOSED)
    if not is_supervisor(actor):
        raise PermissionDenied("A supervisor chooses the owner.")
    owner = _staff_account(owner, "owner", "the owner")
    actor = _recheck(actor, is_supervisor, "A supervisor chooses the owner.")
    if owner.pk == nc.owner_id:
        raise ValidationError({"owner": "This person already owns it."})
    before = {"owner": nc.owner_id}
    nc.owner = owner
    _save(nc)
    record_event(
        actor=actor,
        action="nonconformance.owner_changed",
        obj=nc,
        before=before,
        after={"owner": owner.pk},
        reason=_reason(reason),
    )
    return nc


@acting_change
@history.change(propagate_reason=True)
def record_investigation(
    *, actor, nc, expected_revision, containment, root_cause, similar_cases="", reason=""
):
    """Containment (what was done at once), the root cause, and whether similar
    nonconformities exist or could occur."""
    nc, actor = _work(actor, nc, expected_revision)
    before = snapshot(nc)
    nc.containment = _text(containment, "containment", "Containment", required=False)
    nc.root_cause = _text(root_cause, "root_cause", "The root cause", required=False)
    nc.similar_cases = _text(similar_cases, "similar_cases", "Similar cases", required=False)
    if snapshot(nc) == before:
        raise ValidationError("Change at least one detail before saving.")
    _save(nc)
    _audit(actor, "nonconformance.investigation_recorded", nc, before)
    return nc


def _notice_evidence(actor, nc, number):
    # An owner who cannot manage notices, and callers predating this field, omit it.
    # Only an explicit blank from a manager removes an existing reference.
    if number is None:
        pk = nc.notice_evidence_id
    else:
        if not notices.can_manage(actor):
            raise PermissionDenied("Only a client notice manager can change notice evidence.")
        number = number.strip().upper()
        pk = whole_number(number.removeprefix("CN-"))
        if number and not pk:
            raise ValidationError({"notice_evidence": "Enter a client notice number."})
    if pk is None:
        return None
    if nc.client_notice != ClientNotice.TOLD:
        raise ValidationError(
            {"client_notice": "Select Client told or ask a notice manager to remove the link."}
        )
    # A withdrawal also locks the notice. Read it in a new statement after any lock wait.
    # It does not invalidate an existing reference to what was issued at the time.
    notice = Notice.objects.select_for_update().only("starts_on", "posted_at").filter(pk=pk).first()
    if notice is None or (
        pk != nc.notice_evidence_id and Withdrawal.objects.filter(notice_id=pk).exists()
    ):
        raise ValidationError(
            {"notice_evidence": "Choose a posted notice that has not been withdrawn."}
        )
    issued_on = max(notice.starts_on, notices.today(notice.posted_at))
    if issued_on > min(nc.client_told_on, notices.today()):
        raise ValidationError(
            {"client_told_on": "The notice must have been posted and in effect by this date."}
        )
    return pk


@acting_change
@history.change(propagate_reason=True)
def record_impact(
    *,
    actor,
    nc,
    expected_revision,
    impact,
    impact_assessment,
    client_notice="",
    client_told_on=None,
    client_told_how="",
    client_told_by=None,
    notice_evidence=None,
    reason="",
):
    """The decision on results already reported, what was reviewed to reach it, and whether, when,
    how and by whom the client was told."""
    nc, actor = _work(actor, nc, expected_revision)
    before = snapshot(nc)
    nc.impact = _choice(impact, Impact, "impact", "Choose the decision on reported results.")
    nc.impact_assessment = _text(
        impact_assessment, "impact_assessment", "What was reviewed and the conclusion"
    )
    if client_notice not in ("", *ClientNotice.values):
        raise ValidationError({"client_notice": "Choose whether a client was told."})
    if nc.impact == Impact.AFFECTED and not client_notice:
        raise ValidationError(
            {"client_notice": "Reported results are affected: record whether the client was told."}
        )
    nc.client_notice = client_notice
    if client_notice == ClientNotice.TOLD:
        errors = {}
        if client_told_on is None:
            errors["client_told_on"] = "Enter the date the client was told."
        elif client_told_on > timezone.localdate():
            errors["client_told_on"] = "The date cannot be in the future."
        if client_told_by is None:
            errors["client_told_by"] = "Choose who told the client."
        how = (client_told_how or "").strip()
        if not how:
            errors["client_told_how"] = "Say how the client was told."
        elif len(how) > 160:
            errors["client_told_how"] = "Keep it to 160 characters."
        if errors:
            raise ValidationError(errors)
        nc.client_told_on, nc.client_told_how = client_told_on, how
        nc.client_told_by = _staff_account(client_told_by, "client_told_by", "who told the client")
    else:
        nc.client_told_on, nc.client_told_how, nc.client_told_by = None, "", None
    nc.notice_evidence_id = _notice_evidence(actor, nc, notice_evidence)
    actor = _recheck(actor, lambda current: can_work(current, nc), WORK)
    if snapshot(nc) == before:
        raise ValidationError("Change at least one detail before saving.")
    nc.impact_recorded_by, nc.impact_recorded_at = actor, timezone.now()
    _save(nc)
    _audit(actor, "nonconformance.impact_recorded", nc, before)
    return nc


@acting_change
@history.change(propagate_reason=True)
def change_status(*, actor, nc, expected_revision, status, reason=""):
    """Move an open record between Open, Investigating, Corrective action and Verification.
    Closing and reopening have their own services. Leaving Verification clears its effectiveness
    check, which the history keeps."""
    nc, actor = _work(actor, nc, expected_revision)
    if status not in ACTIVE_STATUSES:
        raise ValidationError(
            {"status": "Choose Open, Investigating, Corrective action or Verification."}
        )
    if status == nc.status:
        raise ValidationError({"status": "It already has this status."})
    before = snapshot(nc)
    if nc.status == Status.VERIFICATION:
        _clear_effectiveness(nc)
    _save(nc, status=status)
    _audit(actor, "nonconformance.status_changed", nc, before, _reason(reason))
    return nc


def _work_changed(nc):
    """An action added or changed: a recorded effectiveness check no longer covers the work, so it
    is cleared (the history keeps it) and must be recorded again before closing. Returns the
    record's values before, for the audit event the caller writes once the revision has advanced
    (_cleared_event), or None when there was no check."""
    if not nc.effectiveness:
        return None
    before = snapshot(nc)
    _clear_effectiveness(nc)
    return before


def _cleared_event(actor, nc, before):
    if before is not None:
        _audit(actor, "nonconformance.effectiveness_cleared", nc, before)


def _clear_effectiveness(nc):
    nc.effectiveness, nc.effectiveness_note = "", ""
    nc.effectiveness_checked_by, nc.effectiveness_checked_at = None, None


@acting_change
@history.change(reason_field="note", propagate_reason=True)
def record_effectiveness(*, actor, nc, expected_revision, result, note):
    """The effectiveness check, in Verification. "Effective" needs every action finished."""
    nc, actor = _work(actor, nc, expected_revision)
    if nc.status != Status.VERIFICATION:
        raise ValidationError("Move it to Verification before checking effectiveness.")
    result = _choice(result, Effectiveness, "result", "Choose the result of the check.")
    note = _text(note, "note", "What was checked")
    if result == Effectiveness.EFFECTIVE and nc.actions.filter(status=ActionStatus.OPEN).exists():
        raise ValidationError(
            {"result": "Finish or cancel the open actions before recording them effective."}
        )
    before = snapshot(nc)
    nc.effectiveness, nc.effectiveness_note = result, note
    nc.effectiveness_checked_by, nc.effectiveness_checked_at = actor, timezone.now()
    _save(nc)
    _audit(actor, "nonconformance.effectiveness_recorded", nc, before)
    return nc


def closing_facts(nc):
    """What closing `nc` signs, besides the closing note: the record, its actions, the decision on
    reported results and the client notice, its effectiveness check, its CAPA decision with the
    CAPAs linked now, its linked records, its links to other nonconformances and its files (with
    their checksums), and the closing's number. `nc` as read under its lock (close) or in the
    closing page's reading. Every staff role reads all of these on the record. Its linked tickets
    are left out: who may read each ticket differs. The record and the people it names are read
    again here, never from a relation an earlier reading cached, so a name read after
    signing.hold_people is the name as held."""
    from .selectors import external_links, related_records

    nc = Nonconformance.objects.select_related(
        "laboratory", "owner", "impact_recorded_by", "client_told_by", "effectiveness_checked_by"
    ).get(pk=nc.pk)

    actions = [
        {
            "id": action.pk,
            "description": action.description,
            "person": person(action.assignee),
            "due_on": day(action.due_on),
            "status": action.get_status_display(),
            "finished": {
                "by": person(action.finished_by),
                "at": moment(action.finished_at),
                "note": action.finish_note,
            }
            if action.finished_at
            else None,
        }
        for action in CorrectiveAction.objects.filter(nonconformance=nc)
        .select_related("assignee", "finished_by")
        .order_by("due_on", "pk")
    ]
    decision = (
        NonconformanceCapaDecision.objects.filter(nonconformance=nc)
        .select_related("decided_by")
        .first()
    )
    capas = (
        CapaLink.objects.filter(nonconformance=nc, removed_at__isnull=True)
        .select_related("capa")
        .order_by("added_at", "pk")
    )
    return {
        "nonconformance": {
            "id": nc.pk,
            "laboratory": laboratory_fact(nc),
            "number": nc.number,
            "title": nc.title,
            "description": nc.description,
            "source": nc.get_source_display(),
            "severity": nc.get_severity_display(),
            "area": nc.area,
            "owner": person(nc.owner),
            "raised_at": moment(nc.raised_at),
            "containment": nc.containment,
            "root_cause": nc.root_cause,
            "similar_cases": nc.similar_cases,
        },
        "impact": {
            "decision": nc.get_impact_display() if nc.impact else "",
            "reviewed": nc.impact_assessment,
            "by": person(nc.impact_recorded_by),
            "at": moment(nc.impact_recorded_at),
            "client_notice": nc.get_client_notice_display() if nc.client_notice else "",
            "client_told_on": day(nc.client_told_on),
            "client_told_how": nc.client_told_how,
            "client_told_by": person(nc.client_told_by),
            **(
                {"notice_evidence": notice_number(nc.notice_evidence_id)}
                if nc.notice_evidence_id
                else {}
            ),
        },
        "actions": actions,
        "effectiveness": {
            "result": nc.get_effectiveness_display() if nc.effectiveness else "",
            "note": nc.effectiveness_note,
            "by": person(nc.effectiveness_checked_by),
            "at": moment(nc.effectiveness_checked_at),
        },
        "capa_decision": {
            "decision": decision.get_decision_display() if decision and decision.decision else "",
            "note": decision.note if decision else "",
            "by": person(decision.decided_by) if decision else None,
            "at": moment(decision.decided_at) if decision else "",
            "capas": [
                {
                    "id": link.capa_id,
                    "number": link.capa.number,
                    "title": link.capa.title,
                    "status": link.capa.get_status_display(),
                }
                for link in capas
            ],
        },
        "records": [
            {
                "system": row.link.system.name,
                "record_type": row.link.get_record_type_display(),
                "scheme": row.link.identifier_scheme,
                "identifier": row.link.identifier,
                "label": row.link.display_label,
                "role": row.get_role_display(),
            }
            for row in external_links(nc)
        ],
        "related": [
            {
                "number": row.other.number,
                "title": row.other.title,
                "how": RELATION_WORDS[row.direction],
            }
            for row in related_records(nc)
        ],
        "files": [
            {
                "id": row.pk,
                "description": row.description,
                "name": row.original_name,
                "size": row.size,
                "sha256": row.sha256,
                "withdrawn": row.withdrawn_at is not None,
            }
            for row in RecordFile.objects.filter(nonconformance=nc).order_by("added_at", "pk")
        ],
        "closing": {"number": NonconformanceClosing.objects.filter(nonconformance=nc).count() + 1},
    }


# How a link to another nonconformance reads from this record (selectors.related_records).
RELATION_WORDS = {
    "related": "Related",
    "recurrence_of": "This is a recurrence of it",
    "recurred_in": "It is a recurrence of this one",
}


@signing_attempt
@acting_change
@history.change(reason_field="note", propagate_reason=True)
def close(
    *,
    actor,
    nc,
    expected_revision,
    note,
    proof=None,
    password_hash=None,
    shown_digest=None,
    request_ref="",
):
    """Close the record, signed by `actor`: a supervisor who is not its owner, once it is in
    Verification with the decision on reported results, every action finished, an effectiveness
    check that allows it and its decision on whether a CAPA is needed. Every condition is checked
    on the locked record (a change to the CAPA decision locks the record first). The closing is a
    sign-off (meaning Approved) of closing_facts and the closing note, kept as a
    NonconformanceClosing. The caller checked the password entered at signing; `password_hash` is
    the stored hash that check accepted, and the account as held must still have it.
    `shown_digest` is signing.facts_digest of the facts the page showed: the closing is refused
    when what it would sign differs."""
    require_staff(actor)
    lock_enabled(MODULE)
    # The CAPAs linked to it are part of what is signed: locked before the record, as every change
    # touching both locks the CAPA first, so none changes (or closes, signing this record's
    # status) while this closing reads and signs it. A link added or removed after this reading
    # advances the record's revision, which the lock below then refuses as stale.
    _lock_linked_capas(nc)
    nc, signer = _lock(actor, nc, expected_revision)
    open_actions = CorrectiveAction.objects.filter(
        nonconformance=nc, status=ActionStatus.OPEN
    ).count()
    if not is_supervisor(signer):
        raise PermissionDenied("A supervisor closes a nonconformance.")
    if password_hash is not None and signer.password != password_hash:
        raise ValidationError({"confirm_password": PASSWORD_CHANGED})
    if refusal := close_refusal(signer, nc, open_actions):
        raise ValidationError(refusal)
    note = _text(note, "note", "A closing note")
    # The people it names and the signer are held too, and both read again under that hold, so a
    # name signed is the person's name until this commits.
    resolve_laboratory(UNCHANGED, current_id=nc.laboratory_id)
    hold_people(closing_facts(nc), signer)
    signer = held_signer(signer)
    if password_hash is not None and signer.password != password_hash:
        raise ValidationError({"confirm_password": PASSWORD_CHANGED})
    # Its linked records, and their systems, are held the same way: a new label or system name
    # waits for the signature. Which records are linked cannot change while the record is locked.
    hold_links(
        ExternalLink.objects.filter(nonconformance=nc, removed_at__isnull=True).values_list(
            "link_id", flat=True
        )
    )
    facts = closing_facts(nc)
    if shown_digest is not None and facts_digest(facts, signer) != shown_digest:
        raise ValidationError(SIGNED_CHANGED)
    number = facts["closing"]["number"]
    sign_off = signoffs.sign(
        signer=signer,
        kind="nc_closing",
        contributors=contributors(nc, "nc_closing"),
        record_revision=nc.revision,
        proof=proof,
        meaning=SignOffMeaning.APPROVED,
        record_type=SIGNED_RECORD,
        record_id=nc.pk,
        facts={**facts, "closing": {"number": number, "note": note}},
        request_ref=request_ref,
    )
    NonconformanceClosing.objects.create(nonconformance=nc, number=number, sign_off_id=sign_off.pk)
    before = snapshot(nc)
    nc.closed_at, nc.closed_by = sign_off.signed_at, signer
    nc.closure_note = note
    _save(nc, status=Status.CLOSED)
    record_event(
        actor=signer,
        action="nonconformance.closed",
        obj=nc,
        before=before,
        after={**snapshot(nc), **sign_off_payload(sign_off, number)},
    )
    return nc


def _lock_linked_capas(nc):
    """Lock the CAPAs linked to `nc` now, in id order, for a closing of `nc` (before `nc`)."""
    ids = CapaLink.objects.filter(
        nonconformance_id=getattr(nc, "pk", nc), removed_at__isnull=True
    ).values("capa_id")
    list(Capa.objects.select_for_update().filter(pk__in=ids).order_by("pk").values_list("pk"))


def lock_linked_nonconformances(capa):
    """Lock the nonconformances linked to `capa` now, in id order, for a closing of `capa` (after
    `capa`, which every change to its links locks first)."""
    ids = CapaLink.objects.filter(capa=capa, removed_at__isnull=True).values("nonconformance_id")
    list(
        Nonconformance.objects.select_for_update()
        .filter(pk__in=ids)
        .order_by("pk")
        .values_list("pk")
    )


def sign_off_payload(sign_off, number):
    """What a closing's audit event records of its signature: the closing's number and the
    sign-off by id, with its meaning, the signer's roles, the time and the checksum."""
    return {
        "closing": number,
        "sign_off": sign_off.pk,
        "meaning": sign_off.meaning,
        "signer_roles": sign_off.signer_roles,
        "signed_at": sign_off.signed_at.isoformat(),
        "checksum": sign_off.checksum,
    }


@acting_change
@history.change(propagate_reason=True)
def reopen(*, actor, nc, expected_revision, reason):
    """Reopen a closed record with a reason (a supervisor). It returns to Investigating; the
    closing and the effectiveness check are cleared from the record and kept in its history, and
    its signed closings stay (NonconformanceClosing). Its
    CAPA decision is brought in line with the CAPAs linked now, which may have changed while it
    was closed (_reconcile_capa_decision)."""
    nc, actor = _lock(actor, nc, expected_revision)
    if not is_supervisor(actor):
        raise PermissionDenied("A supervisor reopens a nonconformance.")
    if refusal := reopen_refusal(actor, nc):
        raise ValidationError(refusal)
    reason = _reason(reason)
    before = snapshot(nc)
    nc.closed_at, nc.closed_by, nc.closure_note = None, None, ""
    _clear_effectiveness(nc)
    _save(nc, status=Status.INVESTIGATING)
    _audit(actor, "nonconformance.reopened", nc, before, reason)
    _reconcile_capa_decision(actor, nc)
    return nc


def _reconcile_capa_decision(actor, nc):
    """A record reopened while a CAPA is linked to it records that a CAPA is needed; one reopened
    with "CAPA needed" and no CAPA linked any more has no decision, recorded again before it
    closes. A closed record's decision does not change when a CAPA is linked or removed. Called
    under the record's lock, which every change to its CAPA links takes."""
    linked = CapaLink.objects.filter(nonconformance=nc, removed_at__isnull=True).exists()
    row = NonconformanceCapaDecision.objects.select_for_update().filter(nonconformance=nc).first()
    decision = row.decision if row is not None else ""
    if linked and decision != CapaDecision.NEEDED:
        row = row or NonconformanceCapaDecision(nonconformance=nc)
        row.decision, row.note = CapaDecision.NEEDED, ""
        row.decided_by, row.decided_at = actor, timezone.now()
        row.save()
        record_event(
            actor=actor,
            action="nonconformance.capa_decision_recorded",
            obj=nc,
            before={"capa_decision": decision},
            after={"capa_decision": CapaDecision.NEEDED},
        )
    elif not linked and decision == CapaDecision.NEEDED:
        row.decision, row.note, row.decided_by, row.decided_at = "", "", None, None
        row.save()
        record_event(
            actor=actor,
            action="nonconformance.capa_decision_cleared",
            obj=nc,
            before={"capa_decision": decision},
            after={"capa_decision": ""},
        )


# Actions


def _action_values(description, assignee, due_on, *, check_date=True):
    errors = {}
    try:
        description = _text(description, "description", "The action", 2000)
    except ValidationError as error:
        errors.update(error.message_dict)
    if due_on is None:
        errors["due_on"] = "Enter a due date."
    elif check_date and due_on < timezone.localdate():
        errors["due_on"] = "Choose today or a later date."
    if assignee is None:
        errors["assignee"] = "Choose who does it."
    if errors:
        raise ValidationError(errors)
    return description, _staff_account(assignee, "assignee", "the person who does it"), due_on


def _locked_action(nc, action):
    locked = (
        CorrectiveAction.objects.select_for_update().filter(pk=action.pk, nonconformance=nc).first()
    )
    if locked is None:
        raise Http404("No such action.")
    return locked


@acting_change
@history.change(propagate_reason=True)
def add_action(*, actor, nc, expected_revision, description, assignee, due_on, reason=""):
    nc, actor = _work(actor, nc, expected_revision)
    description, assignee, due_on = _action_values(description, assignee, due_on)
    actor = _recheck(actor, lambda current: can_work(current, nc), WORK)
    cleared = _work_changed(nc)
    action = CorrectiveAction.objects.create(
        nonconformance=nc,
        description=description,
        assignee=assignee,
        due_on=due_on,
        created_by=actor,
    )
    record_event(actor=actor, action="corrective_action.added", obj=action, after=snapshot(action))
    _save(nc)
    _cleared_event(actor, nc, cleared)
    return action


@acting_change
@history.change(propagate_reason=True)
def update_action(*, actor, nc, expected_revision, action, description, assignee, due_on, reason):
    """Change an open action's text, person or due date, with a reason. A due date already past
    may stay as it is; a new one is today or later."""
    nc, actor = _work(actor, nc, expected_revision)
    action = _locked_action(nc, action)
    actor = _recheck(actor, lambda current: can_work(current, nc), WORK)
    if action.status != ActionStatus.OPEN:
        raise ValidationError("Only an open action changes.")
    description, assignee, due_on = _action_values(
        description, assignee, due_on, check_date=due_on != action.due_on
    )
    actor = _recheck(actor, lambda current: can_work(current, nc), WORK)
    before = snapshot(action)
    action.description = kept_text(description, action.description)
    action.assignee, action.due_on = assignee, due_on
    if snapshot(action) == before:
        raise ValidationError("Change at least one detail before saving.")
    cleared = _work_changed(nc)
    action.save()
    record_event(
        actor=actor,
        action="corrective_action.updated",
        obj=action,
        before=before,
        after=snapshot(action),
        reason=_reason(reason),
    )
    _save(nc)
    _cleared_event(actor, nc, cleared)
    return action


@acting_change
@history.change(reason_field="note", propagate_reason=True)
def finish_action(*, actor, nc, expected_revision, action, done, note):
    """Mark an open action done (its assignee, the owner or a supervisor) or cancel it (the owner
    or a supervisor), with what was done or why."""
    nc, actor = _lock(actor, nc, expected_revision)
    if nc.status == Status.CLOSED:
        raise ValidationError(CLOSED)
    action = _locked_action(nc, action)
    actor = _current_actor(actor)
    if done and not can_finish_action(actor, nc, action):
        raise PermissionDenied("Its assignee, the owner or a supervisor marks an action done.")
    if not done and not can_work(actor, nc):
        raise PermissionDenied("The owner or a supervisor cancels an action.")
    if action.status != ActionStatus.OPEN:
        raise ValidationError("This action is already finished.")
    before = snapshot(action)
    action.status = ActionStatus.DONE if done else ActionStatus.CANCELLED
    action.finished_by, action.finished_at = actor, timezone.now()
    action.finish_note = _text(note, "note", "What was done" if done else "A reason", 2000)
    action.save()
    record_event(
        actor=actor,
        action="corrective_action.done" if done else "corrective_action.cancelled",
        obj=action,
        before=before,
        after=snapshot(action),
    )
    _save(nc)
    return action


# Linked tickets


@acting_change
@history.change
def link_ticket(*, actor, nc, expected_revision, request, reason=""):
    """Link a ticket the actor may read. The ticket's timeline records it."""
    nc, actor = _work(actor, nc, expected_revision)
    ticket = _locked_ticket(actor, request.pk)
    actor = _recheck(actor, lambda current: can_work(current, nc), WORK, ticket=ticket)
    link = _link(actor, nc, ticket, _reason(reason))
    _ticket_event(actor, ticket, "nonconformance_linked", nc)
    _save(nc)
    return link


@acting_change
@history.change
def unlink_ticket(*, actor, nc, expected_revision, link, reason):
    """Remove a linked ticket, with a reason; the link is kept with who removed it. The ticket
    the record was opened from stays linked."""
    nc, actor = _work(actor, nc, expected_revision)
    link = (
        TicketLink.objects.select_for_update()
        .filter(pk=link.pk, nonconformance=nc, removed_at__isnull=True)
        .first()
    )
    if link is None:
        raise Http404("No such linked ticket.")
    ticket = _locked_ticket(actor, link.request_id)
    actor = _recheck(actor, lambda current: can_work(current, nc), WORK, ticket=ticket)
    if ticket.pk == nc.source_request_id:
        raise ValidationError("The complaint it was opened from stays linked.")
    link.removed_by, link.removed_at = actor, timezone.now()
    link.removal_reason = _reason(reason)
    link.save()
    record_event(
        actor=actor,
        action="nonconformance.ticket_unlinked",
        obj=nc,
        before={"ticket_link_id": link.pk, "request_id": ticket.pk},
        reason=link.removal_reason,
    )
    _ticket_event(actor, ticket, "nonconformance_unlinked", nc)
    _save(nc)
    return link


# Linked records in other systems


ALREADY_LINKED = "This record is already linked to this nonconformance."


def _external_payload(external):
    """What the change history keeps of a linked record: ids and codes, never its identifier or
    label (the link's own history, links.services, has those)."""
    return {
        "external_link_id": external.pk,
        "link": str(external.link_id),
        "record_type": external.link.record_type,
        "role": external.role,
    }


@acting_change
@history.change
def link_record(
    *,
    actor,
    nc,
    expected_revision,
    system,
    record_type,
    identifier,
    role,
    identifier_scheme="",
    display_label="",
    url="",
    reason="",
):
    """Link a record in one of the laboratory's other systems to an open record (the owner or a
    supervisor), reusing the link with the same system, record type, scheme and identifier, as a
    ticket's links do. Person-level records (patient, participant, donor) are refused."""
    nc, actor = _work(actor, nc, expected_revision)
    if role not in LinkRole.values:
        raise ValidationError({"role": "Choose what the record is to this nonconformance."})
    link, _created = quality_reference(
        actor,
        system=system,
        record_type=record_type,
        identifier=identifier,
        identifier_scheme=identifier_scheme,
        display_label=display_label,
        url=url,
    )
    actor = _recheck(actor, lambda current: can_work(current, nc), WORK)
    return _attach_record(actor, nc, link, role, reason=_reason(reason))


def _attach_record(actor, nc, link, role, *, reason=""):
    """The caller has authorized and locked the open record and its checked reference."""
    if ExternalLink.objects.filter(nonconformance=nc, link=link, removed_at__isnull=True).exists():
        raise ValidationError(ALREADY_LINKED)
    external = ExternalLink(nonconformance=nc, link=link, role=role, added_by=actor)
    try:
        with transaction.atomic():
            external.save()
    except IntegrityError as error:
        raise ValidationError(ALREADY_LINKED) from error
    record_event(
        actor=actor,
        action="nonconformance.record_linked",
        obj=nc,
        after=_external_payload(external),
        reason=reason,
    )
    _save(nc)
    return external


@acting_change
@history.change(propagate_reason=True)
def unlink_record(*, actor, nc, expected_revision, external_link, reason):
    """Remove a linked record from an open record, with a reason (the owner or a supervisor). The
    row stays with who removed it and why."""
    nc, actor = _work(actor, nc, expected_revision)
    external = (
        ExternalLink.objects.select_for_update()
        .select_related("link")
        .filter(pk=external_link.pk, nonconformance=nc, removed_at__isnull=True)
        .first()
    )
    if external is None:
        raise Http404("No such linked record.")
    actor = _recheck(actor, lambda current: can_work(current, nc), WORK)
    reason = _reason(reason)
    external.removed_by, external.removed_at = actor, timezone.now()
    external.removal_reason = reason
    external.save(update_fields=["removed_by", "removed_at", "removal_reason"])
    record_event(
        actor=actor,
        action="nonconformance.record_unlinked",
        obj=nc,
        before=_external_payload(external),
        reason=reason,
    )
    _save(nc)
    return external


# Equipment is a reference on the nonconformance. Its own history and dates do not change.


EQUIPMENT_LINKED = "nonconformance.equipment_linked"
EQUIPMENT_UNLINKED = "nonconformance.equipment_unlinked"
EQUIPMENT_EVENTS = (EQUIPMENT_LINKED, EQUIPMENT_UNLINKED)


def _equipment_change(actor, nc, expected_revision):
    lock_enabled(equipment_access.MODULE)
    return _work(actor, nc, expected_revision)


def _equipment_event(actor, nc, link, reason, *, removed=False):
    reference = {"equipment_link_id": link.pk, "asset_id": link.asset_id}
    record_event(
        actor=actor,
        action=EQUIPMENT_UNLINKED if removed else EQUIPMENT_LINKED,
        obj=nc,
        before=reference if removed else None,
        after=None if removed else reference,
        reason=reason,
    )
    _save(nc)
    return link


@acting_change
@history.change
def link_equipment(*, actor, nc, expected_revision, equipment, reason):
    """Resolve the tag under the asset lock. Retired items can explain earlier problems."""
    nc, actor = _equipment_change(actor, nc, expected_revision)
    reason = _reason(reason)
    value = _text(equipment, "equipment", "An equipment tag or number", 64)
    candidates = equipment_access.assets(actor).select_for_update()
    if re.fullmatch(NUMBER_PATTERN, value, re.IGNORECASE):
        pk = whole_number(value[3:])
        asset = candidates.filter(pk=pk).first() if pk and pk < 2**63 else None
        if asset and asset.number != value.upper():
            asset = None
    else:
        asset = candidates.alias(tag_key=Lower("tag")).filter(tag_key=Lower(Value(value))).first()
    if asset is None:
        raise ValidationError({"equipment": "No equipment has this tag or number."})
    actor = _recheck(equipment_access.staff(actor), lambda current: can_work(current, nc), WORK)
    if nc.equipment_links.filter(asset=asset, removed_at=None).exists():
        raise ValidationError({"equipment": "This equipment is already linked."})
    link = EquipmentLink.objects.create(nonconformance=nc, asset=asset, added_by=actor)
    return _equipment_event(actor, nc, link, reason)


@acting_change
@history.change
def unlink_equipment(*, actor, nc, expected_revision, link, reason):
    nc, actor = _equipment_change(actor, nc, expected_revision)
    link = (
        nc.equipment_links.select_for_update()
        .filter(pk=link.pk, asset__in=equipment_access.assets(actor), removed_at=None)
        .first()
    )
    if link is None:
        raise Http404("No such equipment link.")
    actor = _recheck(equipment_access.staff(actor), lambda current: can_work(current, nc), WORK)
    link.removed_by, link.removed_at, link.removal_reason = actor, timezone.now(), _reason(reason)
    link.save(update_fields=["removed_by", "removed_at", "removal_reason"])
    return _equipment_event(actor, nc, link, link.removal_reason, removed=True)


# Links between nonconformances


RELATED, RECURRENCE_OF, RECURRED_IN = "related", "recurrence_of", "recurred_in"
RELATIONS = (RELATED, RECURRENCE_OF, RECURRED_IN)
NOT_ITSELF = "Choose another nonconformance: a record is not linked to itself."
ALREADY_RELATED = (
    "These nonconformances are already linked. Remove that link first to link them another way."
)


def _work_pair(actor, nc, other_id, expected_revision):
    """(record, other, actor): the record whose page the change comes from and the other record,
    both locked in number order (so two changes between the same two records, made from either
    page, wait for each other instead of deadlocking), and the acting account read after both
    locks; then the module, the record's revision and who may work it are checked, as _work does.
    The other record may be closed: a link to it changes what its page lists, not the record."""
    require_staff(actor)
    lock_enabled(MODULE)
    locked = {}
    for pk in sorted({nc.pk, other_id}):
        row = Nonconformance.objects.select_for_update().filter(pk=pk).first()
        if row is not None:
            locked[pk] = row
    record = locked.get(nc.pk)
    if record is None:
        raise Http404("No such nonconformance.")
    actor = _current_actor(actor)
    if expected_revision is None or record.revision != expected_revision:
        raise ValidationError(STALE)
    if record.status == Status.CLOSED:
        raise ValidationError(CLOSED)
    if not can_work(actor, record):
        raise PermissionDenied(WORK)
    other = locked.get(other_id)
    if other is None:
        raise Http404("No such nonconformance.")
    history.track("nc", record)
    history.track("nc", other)
    return record, other, actor


def _relation_payload(relation):
    return {
        "relation_id": relation.pk,
        "earlier_id": relation.earlier_id,
        "later_id": relation.later_id,
        "kind": relation.kind,
    }


@acting_change
@history.change(propagate_reason=True)
def add_relation(*, actor, nc, expected_revision, other, relation, reason=""):
    """Link another nonconformance to an open record (its owner or a supervisor): related, this
    record a recurrence of an earlier one (`recurrence_of`), or a later one a recurrence of this
    record (`recurred_in`). Earlier means a lower number. One current link per pair; both records'
    histories record it and both advance their revision, so a page of either drawn before is
    refused as changed since."""
    if relation not in RELATIONS:
        raise ValidationError({"relation": "Choose how they are linked."})
    # Who asks and the page's revision first (_work_pair), then what was chosen.
    nc, other, actor = _work_pair(actor, nc, other.pk, expected_revision)
    if other.pk == nc.pk:
        raise ValidationError({"other": NOT_ITSELF})
    if relation == RECURRENCE_OF and other.pk > nc.pk:
        raise ValidationError(
            {
                "relation": f"{other.number} has a higher number than this nonconformance, so "
                "this one is not a recurrence of it: the recurrence is the one with the higher "
                "number."
            }
        )
    if relation == RECURRED_IN and other.pk < nc.pk:
        raise ValidationError(
            {
                "relation": f"{other.number} has a lower number than this nonconformance, so it "
                "is not a recurrence of this one: the recurrence is the one with the higher "
                "number."
            }
        )
    earlier, later = (nc, other) if nc.pk < other.pk else (other, nc)
    if Relation.objects.filter(earlier=earlier, later=later, removed_at__isnull=True).exists():
        raise ValidationError({"other": ALREADY_RELATED})
    row = Relation(
        earlier=earlier,
        later=later,
        kind=RelationKind.RELATED if relation == RELATED else RelationKind.RECURRENCE,
        added_by=actor,
    )
    try:
        with transaction.atomic():
            row.save()
    except IntegrityError as error:
        raise ValidationError({"other": ALREADY_RELATED}) from error
    for record in (nc, other):
        record_event(
            actor=actor,
            action="nonconformance.relation_added",
            obj=record,
            after=_relation_payload(row),
        )
    _save(nc)
    _save(other)
    return row


@acting_change
@history.change(propagate_reason=True)
def remove_relation(*, actor, nc, expected_revision, relation, reason):
    """Remove the link between an open record and another nonconformance, with a reason (the
    owner or a supervisor of the record whose page it comes from). The row stays with who removed
    it and why; both records' histories record it and both advance their revision."""
    require_staff(actor)
    # The pair never changes, so it is read before the locks to know which records to lock.
    pair = (
        Relation.objects.filter(pk=relation.pk)
        .filter(Q(earlier_id=nc.pk) | Q(later_id=nc.pk))
        .values_list("earlier_id", "later_id")
        .first()
    )
    if pair is None:
        raise Http404("No such linked nonconformance.")
    other_id = pair[1] if pair[0] == nc.pk else pair[0]
    nc, other, actor = _work_pair(actor, nc, other_id, expected_revision)
    row = (
        Relation.objects.select_for_update().filter(pk=relation.pk, removed_at__isnull=True).first()
    )
    if row is None:
        raise Http404("No such linked nonconformance.")
    actor = _recheck(actor, lambda current: can_work(current, nc), WORK)
    reason = _reason(reason)
    row.removed_by, row.removed_at, row.removal_reason = actor, timezone.now(), reason
    row.save(update_fields=["removed_by", "removed_at", "removal_reason"])
    for record in (nc, other):
        record_event(
            actor=actor,
            action="nonconformance.relation_removed",
            obj=record,
            before=_relation_payload(row),
            reason=reason,
        )
    _save(nc)
    _save(other)
    return row


# Files


FILE_WITHDRAWER = "A supervisor withdraws a file."
DESCRIPTION_LIMIT = 200


def _file_payload(record_file):
    """What the change history keeps of a file: its id, size, type and checksum, never its name,
    its description or its content."""
    return {
        "file_id": record_file.pk,
        "size": record_file.size,
        "content_type": record_file.content_type,
        "sha256": record_file.sha256,
    }


@acting_change
@history.change(propagate_reason=True)
def add_files(*, actor, nc, expected_revision, description, files, reason=""):
    """Add one or more files to an open record, with one description, in one change: the owner or
    a supervisor. `files` are attachments.inspection.Inspected; their bytes are inspected again
    here under the limits in force, and the result is what is stored."""
    nc, actor = _work(actor, nc, expected_revision)
    description = _text(description, "description", "A description", DESCRIPTION_LIMIT)
    files = check_batch(files)
    if not files:
        raise ValidationError({"files": "Choose at least one file."})
    stored = []
    for item in files:
        record_file = RecordFile.objects.create(
            nonconformance=nc,
            description=description,
            original_name=item.name,
            extension=item.extension,
            content_type=item.content_type,
            size=item.size,
            sha256=item.sha256,
            added_by=actor,
        )
        RecordFileBlob.objects.create(file=record_file, data=item.data)
        scanning.register(record_file)
        record_event(
            actor=actor,
            action="nonconformance.file_added",
            obj=nc,
            after=_file_payload(record_file),
        )
        stored.append(record_file)
    _save(nc)
    return stored


@acting_change
@history.change(propagate_reason=True)
def withdraw_file(*, actor, nc, expected_revision, record_file, reason):
    """A supervisor withdraws a file, with a reason, from an open or a closed record. It stays
    listed, labelled, with the reason; only a supervisor can still download it."""
    nc, actor = _lock(actor, nc, expected_revision)
    if not is_supervisor(actor):
        raise PermissionDenied(FILE_WITHDRAWER)
    locked = (
        RecordFile.objects.select_for_update().filter(pk=record_file.pk, nonconformance=nc).first()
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
        action="nonconformance.file_withdrawn",
        obj=nc,
        before={**_file_payload(locked), "withdrawn": False},
        after={**_file_payload(locked), "withdrawn": True},
        reason=locked.withdrawal_reason,
    )
    _save(nc)
    return locked
