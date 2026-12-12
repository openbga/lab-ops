"""Changes to internal audits, their auditors, checklists and findings, the records that answer a
finding, and the laboratory's list of finding classes.

Every change runs in one transaction that holds the acting account first (accounts.acting), then
the module's switch (core.modules.lock_enabled), then locks the audit, compares the revision the
page showed, decides who may make the change from the audit and the accounts as they stand under
those locks, writes the change and its audit event (values before and after) and advances the
audit's revision. A change to an auditor, a question, a finding or a finding's link advances it
too, so one revision guards everything the audit's page shows.

Who does what (docs/product.md "Internal audits"): every staff role reads every audit. Supervisors
and holders of the capability Can conduct internal audits ("audit staff") plan audits: the
details, the auditors and the checklist's questions, while the audit is Planned or In progress.
Auditors are chosen from audit staff, and the manager named on an audit is not one of them. The
plan may name the items of the audit programme the audit is planned from: items an approval has
included and that are not removed (internal_audits.programme_services). Each
auditor states that they do not audit their own work; one who belongs to the team responsible
when they state it gives the reason. The lead auditor starts the audit. While it is In progress,
the auditors who have made their statement answer the questions and record findings, and the lead
auditor prepares the report once every auditor has made their statement and every question is
answered. A supervisor independent of that work signs by default. After approval the audit, its
checklist and findings no longer change. The manager named on the audit acknowledges the report.
Until then audit staff can name another manager with a reason.

What was examined. While the audit is in progress, the auditors who have made their statement
list what they examined: a ticket they may open (by its number), a nonconformance or CAPA, a
controlled document (with its version in effect that day) or a record in another system (never
person-level), each with a note, and remove one with a reason; they add files of it. A supervisor
withdraws a file with a reason at any time. The report signs what is listed then.

Findings. From In progress on, audit staff and the manager named on the audit link the
nonconformance or the CAPA that answers a finding, or open one from it (nonconformance.services
and capa_services decide who may open one), and remove a link with a reason. After the report, an
auditor named on the audit, or a supervisor, who is not its manager closes each finding with what
was carried out and how it was checked; a finding whose class needs corrective action is closed
only with a nonconformance or a CAPA linked. The audit closes once its report is acknowledged and
every finding is closed.

Locks are taken in this order: the acting account, this module's switch, the audit, then what the
change touches (an auditor, a question, a finding, a link, a record examined, a file, what the plan
is planned from), the people it names, the programme items a plan names (FOR SHARE), a ticket
examined (FOR SHARE), and last the nonconformance or controlled documents
module's switch and its records, or an external system and its link (links.services), which no
change there takes in the other order.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Max
from django.http import Http404
from django.utils import timezone

from accounts.acting import acting_change
from accounts.roles import AUDIT_CAPABILITY, has_capability, require_staff
from attachments import scanning
from attachments.services import check_batch
from core import history, signing_policy, signoffs
from core.audit import record_event
from core.models import AuditEvent, SignOffMeaning
from core.modules import ModuleOff, lock_enabled
from core.signing import signing_attempt
from desk.permissions import is_supervisor
from links.services import quality_reference
from locations import quality
from nonconformance import capa_services
from nonconformance import services as nc_services
from nonconformance.models import (
    CAPA_PREFIX,
    Capa,
    CapaOrigin,
    Nonconformance,
    Source,
)
from nonconformance.models import NUMBER_PREFIX as NC_PREFIX
from nonconformance.signing import (
    PASSWORD_CHANGED,
    SIGNED_CHANGED,
    day,
    facts_digest,
    held_signer,
    hold_links,
    hold_people,
    moment,
    person,
)
from teams.models import Team, TeamMembership

from .models import (
    EXAMINED_TARGETS,
    NOTED_ANSWERS,
    NUMBER_PREFIX,
    PLAN_STATUSES,
    Answer,
    Audit,
    AuditAuditor,
    AuditCoverage,
    AuditFile,
    AuditFileBlob,
    AuditSettings,
    AuditStatus,
    ChecklistQuestion,
    ExaminedKind,
    ExaminedRecord,
    Finding,
    FindingLink,
    Programme,
    ProgrammeItem,
    finding_code,
)

MODULE = "internal_audits"
NC_MODULE = "nonconformance"
SIGNED_RECORD = "internal_audits.audit"
STALE = "This audit changed after you opened it. Reload it and review the latest details."
CLOSED = "This audit is closed."
PLANNER = "Supervisors and holders of Can conduct internal audits plan audits."
PLAN_FROZEN = "The report is signed: the audit, its auditors and its checklist no longer change."
AUDITOR = "An auditor named on this audit records it."
NOT_STATED = (
    "Make your statement that you do not audit your own work in this audit before you record it."
)
STARTER = "The lead auditor starts the audit."
NOT_IN_PROGRESS = "This is recorded while the audit is in progress."
PREPARER = "The lead auditor prepares the report."
SIGNER = "A supervisor other than the named manager signs the report."
PREPARE_FIRST = "The lead auditor must prepare the report for this revision of the audit."
PREPARED = "internal_audit.report_prepared"
ACKNOWLEDGER = "The manager named on this audit acknowledges the report."
FOLLOWER = "Audit staff and the manager named on this audit link the records that answer a finding."
CLOSER = "An auditor named on this audit, or a supervisor, who is not its manager closes a finding."
SETTINGS_KEEPER = "Supervisors keep the list of finding classes."
SETTINGS_STALE = (
    "The finding classes changed after you opened this page. Reload it and review them."
)
FINDING_GONE = "This finding was withdrawn or closed."
QUESTION_ANSWERED = "This question is answered: it no longer changes or goes."
MANAGER_UNAVAILABLE = (
    "Another manager is named on the audit's plan before the report, or here before the report "
    "is acknowledged."
)
QUESTION_CITED = "A finding refers to this question: it stays on the checklist."
ITEM_UNAVAILABLE = (
    "Choose items of the audit programme that an approval has included and that are not removed."
)
NC_OFF = (
    "The nonconformance module is not in use: an administrator switches it on before a "
    "nonconformance or CAPA can answer a finding."
)
TEXT_LIMIT = 4000
QUESTION_LIMIT = 200  # questions on one audit, removed ones not counted
CLASS_LIMIT = 20  # classes in each of the two lists
CLASS_LENGTH = 80


# ------------------------------------------------------------------------------ who


def can_conduct(user):
    """Audit staff: a supervisor or a holder of Can conduct internal audits."""
    return is_supervisor(user) or has_capability(user, AUDIT_CAPABILITY)


def live_auditors(audit):
    return AuditAuditor.objects.filter(audit=audit, removed_at__isnull=True)


def auditor_row(user, audit):
    """The live auditor row of `user` on `audit`, or None."""
    return live_auditors(audit).filter(user_id=getattr(user, "pk", None)).first()


def is_lead(user, audit):
    row = auditor_row(user, audit)
    return row is not None and row.is_lead


def can_follow_up(user, audit):
    """Audit staff, or the manager named on the audit."""
    return audit.manager_id == getattr(user, "pk", None) or can_conduct(user)


def can_close_findings(user, audit):
    """An auditor named on the audit or a supervisor, holding audit staff's grant, and not the
    manager named on it."""
    if audit.manager_id == getattr(user, "pk", None) or not can_conduct(user):
        return False
    return is_supervisor(user) or auditor_row(user, audit) is not None


def report_refusal(audit, unstated=None, unanswered=None):
    """Why the report cannot be signed now ("" when it can): the audit must be in progress, every
    auditor must have made their statement and every question must be answered."""
    if audit.status != AuditStatus.IN_PROGRESS:
        return NOT_IN_PROGRESS if audit.status == AuditStatus.PLANNED else PLAN_FROZEN
    unstated = (
        live_auditors(audit).filter(stated_at__isnull=True).count()
        if unstated is None
        else unstated
    )
    if unstated:
        return "Every auditor makes their statement before the report is signed."
    unanswered = (
        live_questions(audit).filter(answer="").count() if unanswered is None else unanswered
    )
    if unanswered:
        return "Answer every question of the checklist before the report is signed."
    return ""


def finding_close_refusal(audit, finding, linked=None):
    """Why a finding cannot be closed now ("" when it can)."""
    if not audit.is_reported:
        return "Findings are closed after the report is signed."
    if finding.withdrawn_at is not None or finding.closed_at is not None:
        return FINDING_GONE
    if finding.needs_action:
        if linked is None:
            linked = live_links(finding).exists()
        if not linked:
            return (
                "Link the nonconformance or CAPA that answers this finding before closing it: its "
                "class needs corrective action."
            )
    return ""


def follow_up_refusal(audit, finding, removing=False):
    """Why records answering the finding cannot be linked (or, `removing`, removed) now ("" when
    they can). A withdrawn finding takes no new record, and its links can still be removed; a
    closed finding's links no longer change."""
    if audit.status == AuditStatus.PLANNED:
        return "Records answering a finding are linked once the audit has started."
    if finding.closed_at is not None or (finding.withdrawn_at is not None and not removing):
        return FINDING_GONE
    return ""


def live_questions(audit):
    return ChecklistQuestion.objects.filter(audit=audit, removed_at__isnull=True)


def live_findings(audit):
    return Finding.objects.filter(audit=audit, withdrawn_at__isnull=True)


def live_links(finding):
    return FindingLink.objects.filter(finding=finding, removed_at__isnull=True)


# ------------------------------------------------------------------------------ helpers

_text = nc_services._text
_reason = nc_services._reason
_staff_account = nc_services._staff_account
_current_actor = nc_services._current_actor
kept_text = nc_services.kept_text


def _recheck(actor, allowed, message):
    actor = _current_actor(actor)
    if not allowed(actor):
        raise PermissionDenied(message)
    return actor


def _lock(actor, audit, expected_revision):
    """(audit, actor): the audit locked for a change and the acting account read after the lock,
    once the module, the account and the revision are checked."""
    require_staff(actor)
    lock_enabled(MODULE)
    locked = Audit.objects.select_for_update().filter(pk=getattr(audit, "pk", audit)).first()
    if locked is None:
        raise Http404("No such audit.")
    actor = _current_actor(actor)
    if expected_revision is None or locked.revision != expected_revision:
        raise ValidationError(STALE)
    history.track("audit", locked)
    return locked, actor


def _plan_lock(actor, audit, expected_revision):
    """(audit, actor) for audit staff's change to the plan or the checklist's questions."""
    locked, actor = _lock(actor, audit, expected_revision)
    if locked.status not in PLAN_STATUSES:
        raise ValidationError(CLOSED if locked.is_closed else PLAN_FROZEN)
    if not can_conduct(actor):
        raise PermissionDenied(PLANNER)
    return locked, actor


def _recording(actor, audit, expected_revision, refusal=None):
    """(audit, actor) for an auditor's record (an answer, a finding) while the audit is in
    progress: a live auditor on it, holding audit staff's grant, who has made their statement.
    `refusal(audit)`, when given, says why the audit's state refuses the record ("" when it
    does not)."""
    locked, actor = _lock(actor, audit, expected_revision)
    if refusal is not None and (message := refusal(locked)):
        raise ValidationError(message)
    if locked.status != AuditStatus.IN_PROGRESS:
        raise ValidationError(PLAN_FROZEN if locked.is_reported else NOT_IN_PROGRESS)
    row = auditor_row(actor, locked)
    if row is None or not can_conduct(actor):
        raise PermissionDenied(AUDITOR)
    if row.stated_at is None:
        raise ValidationError(NOT_STATED)
    return locked, actor


def _save(audit):
    audit.revision += 1
    audit.save()


def _event(actor, action, audit, before=None, after=None, reason=""):
    record_event(actor=actor, action=action, obj=audit, before=before, after=after, reason=reason)


def _date(value, field, label):
    if value is None:
        raise ValidationError({field: f"Enter {label}."})
    return value


def laboratory_today():
    """Today in the laboratory's time zone (settings.TIME_ZONE), whatever zone a caller has
    activated: response dates and what is overdue count its days."""
    return timezone.localdate(timezone.now(), timezone.get_default_timezone())


_today = laboratory_today


# ------------------------------------------------------------------------------ the plan


def _details(title, areas, processes, requirements, criteria, planned_from, planned_to):
    details = {
        "title": _text(title, "title", "A title", 160),
        "areas": _text(areas, "areas", "The areas audited", 1000),
        "processes": _text(processes, "processes", "The processes", 1000, required=False),
        "requirements": _text(
            requirements, "requirements", "The requirements and documents", 2000, required=False
        ),
        "criteria": _text(criteria, "criteria", "The audit criteria", 2000),
        "planned_from": _date(planned_from, "planned_from", "the first day"),
        "planned_to": _date(planned_to, "planned_to", "the last day"),
    }
    if details["planned_to"] < details["planned_from"]:
        raise ValidationError({"planned_to": "Choose the first day or a later one."})
    return details


def _team(team):
    found = Team.objects.filter(pk=getattr(team, "pk", team), is_active=True).first()
    if found is None:
        raise ValidationError({"team": "Choose an active team."})
    return found


def _auditor_account(user, field):
    """`user` as it stands now, locked: an active staff account holding audit staff's grant."""
    current = _staff_account(user, field, "an auditor")
    if not can_conduct(current):
        raise ValidationError(
            {
                field: f"{signoffs.name_of(current)} is not a supervisor and does not hold Can "
                "conduct internal audits."
            }
        )
    return current


def _people(team, manager, lead, auditors):
    """The team, manager, lead auditor and other auditors chosen, as they stand now: each person
    locked in id order (so two plans naming the same people take them in the same order)."""
    team = _team(team)
    if lead is None:
        raise ValidationError({"lead": "Choose the lead auditor."})
    if manager is None:
        raise ValidationError({"manager": "Choose the manager of what is audited."})
    others = []
    for user in auditors:
        if user is not None and user.pk != lead.pk and user.pk not in {o.pk for o in others}:
            others.append(user)
    ids = {lead.pk, *(user.pk for user in others)}
    if manager.pk in ids:
        raise ValidationError(
            {"manager": "The manager named on the audit is not one of its auditors."}
        )
    people = {}
    for pk in sorted({*ids, manager.pk}):
        if pk == manager.pk:
            people[pk] = _staff_account(manager, "manager", "the manager")
        else:
            people[pk] = _auditor_account(
                next(user for user in [lead, *others] if user.pk == pk),
                "lead" if pk == lead.pk else "auditors",
            )
    return team, people[manager.pk], people[lead.pk], [people[user.pk] for user in others]


def plan_payload(audit):
    """What an audit event records of the plan: its details by value and its people by id."""
    rows = list(live_auditors(audit).order_by("pk"))
    return {
        "title": audit.title,
        "areas": audit.areas,
        "laboratory_id": audit.laboratory_id,
        "processes": audit.processes,
        "requirements": audit.requirements,
        "criteria": audit.criteria,
        "planned_from": day(audit.planned_from),
        "planned_to": day(audit.planned_to),
        "team_id": audit.team_id,
        "manager_id": audit.manager_id,
        "lead_id": next((row.user_id for row in rows if row.is_lead), None),
        "auditor_ids": sorted(row.user_id for row in rows),
        "programme_item_ids": sorted(live_coverage(audit).values_list("item_id", flat=True)),
    }


def live_coverage(audit):
    """The programme items an audit is planned from now (AuditCoverage rows not taken off)."""
    return AuditCoverage.objects.filter(audit=audit, removed_at__isnull=True)


def _programme_items(items, current=()):
    """The ids of the programme items a plan names, each held FOR SHARE until the change commits,
    in id order (a removal or an approval of one waits for the plan): an item the plan already
    names (`current`), or one that is not removed and that an approval has included."""
    ids = sorted({getattr(item, "pk", item) for item in items if item is not None})
    if not ids:
        return []
    table = connection.ops.quote_name(ProgrammeItem._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT id, removed_at IS NULL AND approved_in IS NOT NULL FROM {table} "
            "WHERE id = ANY(%s) ORDER BY id FOR SHARE",
            [ids],
        )
        plannable = dict(cursor.fetchall())
    for pk in ids:
        if pk not in plannable or not (plannable[pk] or pk in current):
            raise ValidationError({"items": ITEM_UNAVAILABLE})
    return ids


@acting_change
@history.change
def create_audit(
    *,
    actor,
    title,
    areas,
    processes,
    requirements,
    criteria,
    planned_from,
    planned_to,
    team,
    manager,
    lead,
    auditors=(),
    items=(),
    laboratory=quality.UNCHANGED,
):
    """Plan an audit (audit staff): Planned, with its lead auditor and other auditors, and the
    approved programme items it is planned from, if any."""
    require_staff(actor)
    lock_enabled(MODULE)
    actor = _current_actor(actor)
    if not can_conduct(actor):
        raise PermissionDenied(PLANNER)
    details = _details(title, areas, processes, requirements, criteria, planned_from, planned_to)
    team, manager, lead, others = _people(team, manager, lead, auditors)
    item_ids = _programme_items(items)
    # A single source supplies the default only. An explicit None always means organization.
    if laboratory is quality.UNCHANGED and len(item_ids) == 1:
        item = ProgrammeItem.objects.select_related("laboratory").get(pk=item_ids[0])
        laboratory = quality.active_laboratory(item)
    details["laboratory"] = quality.resolve_laboratory(laboratory)
    actor = _recheck(actor, can_conduct, PLANNER)
    audit = Audit.objects.create(**details, team=team, manager=manager, created_by=actor)
    history.track("audit", audit, created=True)
    audit.number = f"{NUMBER_PREFIX}{audit.pk:06d}"
    audit.save(update_fields=["number"])
    AuditAuditor.objects.create(audit=audit, user=lead, is_lead=True, added_by=actor)
    for user in others:
        AuditAuditor.objects.create(audit=audit, user=user, added_by=actor)
    for pk in item_ids:
        AuditCoverage.objects.create(audit=audit, item_id=pk, added_by=actor)
    _event(
        actor,
        "internal_audit.created",
        audit,
        after={"number": audit.number, **plan_payload(audit)},
    )
    return audit


@acting_change
@history.change
def update_plan(
    *,
    actor,
    audit,
    expected_revision,
    title,
    areas,
    processes,
    requirements,
    criteria,
    planned_from,
    planned_to,
    team,
    manager,
    lead,
    auditors=(),
    items=None,
    laboratory=quality.UNCHANGED,
    reason="",
):
    """Change the plan of a Planned or In progress audit (audit staff), with a reason.
    A person no longer named is removed, their row kept; a person named again starts
    without a statement. A new team responsible removes and names again every auditor who has
    made their statement, so each states again against the new team. A programme item no longer
    named is taken off the plan, its row kept; an item the plan names already stays on it after a
    removal from the programme, and a new one must be approved and not removed. `items` None
    (a form that does not offer them) leaves the plan's items as they are."""
    audit, actor = _plan_lock(actor, audit, expected_revision)
    details = _details(title, areas, processes, requirements, criteria, planned_from, planned_to)
    details = {
        name: kept_text(value, getattr(audit, name)) if isinstance(value, str) else value
        for name, value in details.items()
    }
    reason = _reason(reason)
    team, manager, lead, others = _people(team, manager, lead, auditors)
    covered = {row.item_id: row for row in live_coverage(audit).select_for_update()}
    item_ids = sorted(covered) if items is None else _programme_items(items, current=covered)
    details["laboratory"] = quality.resolve_laboratory(laboratory, current_id=audit.laboratory_id)
    actor = _recheck(actor, can_conduct, PLANNER)
    before = plan_payload(audit)
    team_changed = team.pk != audit.team_id
    for name, value in details.items():
        setattr(audit, name, value)
    audit.team, audit.manager = team, manager
    now = timezone.now()
    wanted = {lead.pk: True, **{user.pk: False for user in others}}
    rows = {row.user_id: row for row in live_auditors(audit).select_for_update()}
    restated = []
    for pk, row in rows.items():
        if pk not in wanted or (team_changed and row.stated_at is not None):
            row.removed_at, row.removed_by = now, actor
            row.save(update_fields=["removed_at", "removed_by"])
            if pk in wanted:
                restated.append(pk)
    # The lead's flag moves after every removal, so one lead is live at each step.
    kept = {pk: row for pk, row in rows.items() if row.removed_at is None}
    for pk, row in kept.items():
        if row.is_lead and not wanted[pk]:
            row.is_lead = False
            row.save(update_fields=["is_lead"])
    for pk, is_lead_now in wanted.items():
        row = kept.get(pk)
        if row is None:
            AuditAuditor.objects.create(
                audit=audit, user_id=pk, is_lead=is_lead_now, added_by=actor
            )
        elif row.is_lead != is_lead_now:
            row.is_lead = is_lead_now
            row.save(update_fields=["is_lead"])
    for pk, row in covered.items():
        if pk not in item_ids:
            row.removed_at, row.removed_by = now, actor
            row.save(update_fields=["removed_at", "removed_by"])
    for pk in item_ids:
        if pk not in covered:
            AuditCoverage.objects.create(audit=audit, item_id=pk, added_by=actor)
    after = plan_payload(audit)
    if after == before:
        raise ValidationError("Change at least one detail before saving.")
    _save(audit)
    if restated:
        after["statements_cleared_for"] = sorted(restated)
    _event(actor, "internal_audit.plan_updated", audit, before=before, after=after, reason=reason)
    return audit


@acting_change
@history.change
def change_manager(*, actor, audit, expected_revision, manager, reason):
    """Name another manager of what is audited (audit staff) after the report is signed and before
    it is acknowledged, with a reason; never one of the auditors."""
    audit, actor = _lock(actor, audit, expected_revision)
    if audit.status != AuditStatus.REPORTED or audit.acknowledged_at is not None:
        raise ValidationError(MANAGER_UNAVAILABLE)
    if not can_conduct(actor):
        raise PermissionDenied(PLANNER)
    reason = _reason(reason)
    if manager is None:
        raise ValidationError({"manager": "Choose the manager of what is audited."})
    if manager.pk == audit.manager_id:
        raise ValidationError({"manager": "Choose someone other than the manager named now."})
    if live_auditors(audit).filter(user_id=manager.pk).exists():
        raise ValidationError(
            {"manager": "The manager named on the audit is not one of its auditors."}
        )
    if (report := report_sign_off(audit)) and manager.pk == report.signed_by_id:
        raise ValidationError({"manager": "Choose someone other than the report signer."})
    manager = _staff_account(manager, "manager", "the manager")
    actor = _recheck(actor, can_conduct, PLANNER)
    before = {"manager_id": audit.manager_id}
    audit.manager = manager
    _save(audit)
    _event(
        actor,
        "internal_audit.manager_changed",
        audit,
        before=before,
        after={"manager_id": manager.pk},
        reason=reason,
    )
    return audit


@acting_change
@history.change
def state_independence(*, actor, audit, expected_revision, reason="", shown_in_team=None):
    """The acting auditor states that they do not audit their own work in this audit. One who
    belongs to the team responsible, as their memberships stand under their own hold, gives the
    reason they audit it all the same, and that they belonged to it is kept."""
    audit, actor = _lock(actor, audit, expected_revision)
    if audit.status not in PLAN_STATUSES:
        raise ValidationError(CLOSED if audit.is_closed else PLAN_FROZEN)
    row = live_auditors(audit).select_for_update().filter(user=actor).first()
    if row is None or not can_conduct(actor):
        raise PermissionDenied("Only an auditor named on this audit makes this statement.")
    if row.stated_at is not None:
        raise ValidationError("You have made your statement on this audit already.")
    # The acting account's memberships are held since the change began (accounts.acting).
    in_team = TeamMembership.objects.filter(team_id=audit.team_id, user=actor).exists()
    if shown_in_team is not None and shown_in_team != in_team:
        raise ValidationError(
            "Your membership of the team responsible changed. "
            "Reopen the statement and review the reason."
        )
    if in_team:
        reason = _text(
            reason,
            "reason",
            f"You belong to {audit.team.name}, the team responsible: the reason you audit it",
            1000,
        )
    row.stated_at, row.stated_in_team = timezone.now(), in_team
    row.statement_reason = reason if in_team else ""
    row.save(update_fields=["stated_at", "stated_in_team", "statement_reason"])
    _save(audit)
    _event(
        actor,
        "internal_audit.auditor_stated",
        audit,
        after={"auditor_id": row.pk, "user_id": actor.pk, "in_team": in_team},
        reason=reason,
    )
    return audit


@acting_change
@history.change(propagate_reason=True)
def start(*, actor, audit, expected_revision, reason=""):
    """The lead auditor starts a Planned audit: In progress."""
    audit, actor = _lock(actor, audit, expected_revision)
    if audit.status != AuditStatus.PLANNED:
        raise ValidationError("This audit has started already.")
    if not is_lead(actor, audit) or not can_conduct(actor):
        raise PermissionDenied(STARTER)
    audit.status = AuditStatus.IN_PROGRESS
    audit.started_at, audit.started_by = timezone.now(), actor
    _save(audit)
    _event(
        actor,
        "internal_audit.started",
        audit,
        before={"status": AuditStatus.PLANNED},
        after={"status": audit.status},
    )
    return audit


# ------------------------------------------------------------------------------ the checklist


def _locked_question(audit, question):
    locked = (
        ChecklistQuestion.objects.select_for_update()
        .filter(pk=getattr(question, "pk", question), audit=audit, removed_at__isnull=True)
        .first()
    )
    if locked is None:
        raise Http404("No such question.")
    return locked


def _question_lines(text):
    lines = [" ".join(line.split()) for line in (text or "").splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        raise ValidationError({"questions": "Write at least one question."})
    for number, line in enumerate(lines, start=1):
        if len(line) > 1000:
            raise ValidationError(
                {"questions": f"Question {number} takes more than 1000 characters."}
            )
    return lines


def question_payload(question):
    return {
        "question_id": question.pk,
        "number": question.number,
        "text": question.text,
        "reference": question.reference,
    }


@acting_change
@history.change(propagate_reason=True)
def add_questions(*, actor, audit, expected_revision, questions, reference="", reason=""):
    """Add questions to the checklist (audit staff), one for each line of `questions`, numbered
    after the audit's last."""
    audit, actor = _plan_lock(actor, audit, expected_revision)
    lines = _question_lines(questions)
    reference = _text(reference, "reference", "The requirement or clause", 200, required=False)
    if live_questions(audit).count() + len(lines) > QUESTION_LIMIT:
        raise ValidationError(
            {"questions": f"An audit's checklist holds at most {QUESTION_LIMIT} questions."}
        )
    last = ChecklistQuestion.objects.filter(audit=audit).aggregate(last=Max("number"))["last"]
    added = []
    for offset, line in enumerate(lines, start=1):
        added.append(
            ChecklistQuestion.objects.create(
                audit=audit,
                number=(last or 0) + offset,
                text=line,
                reference=reference,
                added_by=actor,
            )
        )
    _save(audit)
    _event(
        actor,
        "internal_audit.questions_added",
        audit,
        after={"questions": [question_payload(question) for question in added]},
    )
    return added


@acting_change
@history.change(propagate_reason=True)
def update_question(*, actor, audit, expected_revision, question, text, reference="", reason=""):
    """Change a question that has no answer yet (audit staff)."""
    audit, actor = _plan_lock(actor, audit, expected_revision)
    question = _locked_question(audit, question)
    if question.answer:
        raise ValidationError(QUESTION_ANSWERED)
    text = " ".join(_text(text, "text", "The question", 1000).split())
    reference = _text(reference, "reference", "The requirement or clause", 200, required=False)
    before = question_payload(question)
    question.text, question.reference = text, reference
    if question_payload(question) == before:
        raise ValidationError("Change the question before saving.")
    question.save(update_fields=["text", "reference"])
    _save(audit)
    _event(
        actor,
        "internal_audit.question_updated",
        audit,
        before=before,
        after=question_payload(question),
    )
    return question


@acting_change
@history.change(propagate_reason=True)
def remove_question(*, actor, audit, expected_revision, question, reason=""):
    """Remove a question that has no answer yet (audit staff); it is kept as removed."""
    audit, actor = _plan_lock(actor, audit, expected_revision)
    question = _locked_question(audit, question)
    if question.answer:
        raise ValidationError(QUESTION_ANSWERED)
    if live_findings(audit).filter(question=question).exists():
        raise ValidationError(QUESTION_CITED)
    question.removed_at, question.removed_by = timezone.now(), actor
    question.save(update_fields=["removed_at", "removed_by"])
    _save(audit)
    _event(actor, "internal_audit.question_removed", audit, before=question_payload(question))
    return question


@acting_change
@history.change(propagate_reason=True)
def answer_question(*, actor, audit, expected_revision, question, answer, note="", reason=""):
    """An auditor answers a question while the audit is in progress: conforming, a finding, an
    observation or not examined, with a note (required except for conforming). Answering again
    replaces the answer; its history keeps each."""
    audit, actor = _recording(actor, audit, expected_revision)
    question = _locked_question(audit, question)
    if answer not in Answer.values:
        raise ValidationError({"answer": "Choose an answer."})
    note = _text(note, "note", "A note", 2000, required=answer in NOTED_ANSWERS)
    note = kept_text(note, question.note)
    before = {"answer": question.answer, "note": question.note}
    if before == {"answer": answer, "note": note}:
        raise ValidationError("Change the answer or its note before saving.")
    question.answer, question.note = answer, note
    question.answered_by, question.answered_at = actor, timezone.now()
    question.save(update_fields=["answer", "note", "answered_by", "answered_at"])
    _save(audit)
    _event(
        actor,
        "internal_audit.question_answered",
        audit,
        before={"question_id": question.pk, **before},
        after={"question_id": question.pk, "answer": answer, "note": note},
    )
    return question


# ------------------------------------------------------------------------------ findings


def current_settings(lock=False, share=False):
    """The laboratory's finding classes (unsaved, revision 0, before the first save). `lock`
    locks the row for a save, creating it first when there is none, so two first saves take
    turns and the second finds the first's revision; `share` holds it FOR SHARE, so a save waits
    for a finding that is recording a class from it."""
    if lock:
        AuditSettings.objects.bulk_create([AuditSettings(pk=1, revision=0)], ignore_conflicts=True)
        return AuditSettings.objects.select_for_update().get(pk=1)
    if share:
        # Read and held in one statement: the row returned is the row held. With no row there is
        # no class to choose either.
        rows = list(
            AuditSettings.objects.raw(
                f"SELECT * FROM {AuditSettings._meta.db_table} WHERE id = 1 FOR SHARE"
            )
        )
        return rows[0] if rows else AuditSettings(pk=1, revision=0)
    return AuditSettings.objects.filter(pk=1).first() or AuditSettings(pk=1, revision=0)


def classes_of(settings_row):
    """[(class, needs corrective action)] in the laboratory's order: those that need it first."""
    return [(name, True) for name in settings_row.action_classes] + [
        (name, False) for name in settings_row.other_classes
    ]


CLASS_MOVED = {
    True: "This class moved to the classes that need corrective action after you opened this "
    "form. Choose the class again.",
    False: "This class moved to the classes that need no corrective action after you opened this "
    "form. Choose the class again.",
}


def class_choice(name, needs_action):
    """A class as a finding's form offers it: whether it needs corrective action, then its name
    ("1:Major nonconformity"), so a save knows which of the two lists the person chose from
    (parse_choice reads it back; the services take the name and the rule apart)."""
    return f"{1 if needs_action else 0}:{name}"


def parse_choice(value):
    """(class name, the rule it was offered with) of a form's value (class_choice); (value, None)
    for a value that is not one."""
    value = value or ""
    if value[:2] in ("1:", "0:"):
        return value[2:], value[0] == "1"
    return value, None


def _class(value, current=None, shown=None):
    """(class, needs action) for the class named `value`, as written: the one a finding holds
    already (`current`), kept with its rule, or one on the laboratory's list now. `shown` is the
    rule the form offered it with (None from a caller that names a class alone): a class now on
    the other list is then refused. The list is held FOR SHARE (a save of the classes waits for
    this change)."""
    value = (value or "").strip()
    if current is not None and value == current[0] and shown in (None, current[1]):
        return current
    for name, needs_action in classes_of(current_settings(share=True)):
        if name == value:
            if shown is not None and shown != needs_action:
                raise ValidationError({"finding_class": CLASS_MOVED[needs_action]})
            return name, needs_action
    raise ValidationError({"finding_class": "Choose a class from the laboratory's list."})


def _finding_values(
    statement, finding_class, requirement, evidence, respond_by, current=None, shown=None
):
    errors = {}
    values = {}
    for field, raw, label, limit in (
        ("statement", statement, "What was found", 1000),
        ("requirement", requirement, "The requirement", 1000),
        ("evidence", evidence, "The evidence", TEXT_LIMIT),
    ):
        try:
            values[field] = _text(raw, field, label, limit)
        except ValidationError as error:
            errors.update(error.message_dict)
    try:
        values["finding_class"], values["needs_action"] = _class(
            finding_class,
            (current.finding_class, current.needs_action) if current else None,
            shown,
        )
    except ValidationError as error:
        errors.update(error.message_dict)
    needs_action = values.get("needs_action")
    if respond_by is None and needs_action:
        errors["respond_by"] = "A finding of this class needs a date for the response."
    elif (
        respond_by is not None
        and respond_by < _today()
        and not (current is not None and respond_by == current.respond_by)
    ):
        errors["respond_by"] = "Choose today or a later date."
    if errors:
        raise ValidationError(errors)
    values["respond_by"] = respond_by
    if current is not None:
        for field in ("statement", "requirement", "evidence"):
            values[field] = kept_text(values[field], getattr(current, field))
    return values


def _question_of(audit, question):
    if question is None:
        return None
    found = live_questions(audit).filter(pk=getattr(question, "pk", question)).first()
    if found is None:
        raise ValidationError({"question": "Choose a question of this audit's checklist."})
    return found


def finding_payload(finding):
    return {
        "finding_id": finding.pk,
        "number": finding.number,
        "question_id": finding.question_id,
        "statement": finding.statement,
        "finding_class": finding.finding_class,
        "needs_action": finding.needs_action,
        "requirement": finding.requirement,
        "evidence": finding.evidence,
        "respond_by": day(finding.respond_by),
    }


def _locked_finding(audit, finding):
    locked = (
        Finding.objects.select_for_update()
        .filter(pk=getattr(finding, "pk", finding), audit=audit)
        .first()
    )
    if locked is None:
        raise Http404("No such finding.")
    return locked


@acting_change
@history.change(propagate_reason=True)
def record_finding(
    *,
    actor,
    audit,
    expected_revision,
    statement,
    finding_class,
    requirement,
    evidence,
    respond_by=None,
    question=None,
    class_rule=None,
    reason="",
):
    """An auditor records a finding while the audit is in progress, numbered in the audit.
    `class_rule`: whether the class needed corrective action as the form offered it (None from a
    caller that names the class alone); a class since moved to the other list is refused."""
    audit, actor = _recording(actor, audit, expected_revision)
    values = _finding_values(
        statement, finding_class, requirement, evidence, respond_by, shown=class_rule
    )
    question = _question_of(audit, question)
    last = Finding.objects.filter(audit=audit).aggregate(last=Max("number"))["last"]
    finding = Finding.objects.create(
        audit=audit, number=(last or 0) + 1, question=question, recorded_by=actor, **values
    )
    _save(audit)
    _event(actor, "internal_audit.finding_recorded", audit, after=finding_payload(finding))
    return finding


@acting_change
@history.change(propagate_reason=True)
def update_finding(
    *,
    actor,
    audit,
    expected_revision,
    finding,
    statement,
    finding_class,
    requirement,
    evidence,
    respond_by=None,
    question=None,
    class_rule=None,
    reason="",
):
    """An auditor changes a finding while the audit is in progress (`class_rule` as for
    record_finding)."""
    audit, actor = _recording(actor, audit, expected_revision)
    finding = _locked_finding(audit, finding)
    if finding.withdrawn_at is not None:
        raise ValidationError(FINDING_GONE)
    values = _finding_values(
        statement,
        finding_class,
        requirement,
        evidence,
        respond_by,
        current=finding,
        shown=class_rule,
    )
    values["question"] = _question_of(audit, question)
    before = finding_payload(finding)
    for name, value in values.items():
        setattr(finding, name, value)
    if finding_payload(finding) == before:
        raise ValidationError("Change the finding before saving.")
    finding.save()
    _save(audit)
    _event(
        actor,
        "internal_audit.finding_updated",
        audit,
        before=before,
        after=finding_payload(finding),
    )
    return finding


@acting_change
@history.change
def withdraw_finding(*, actor, audit, expected_revision, finding, reason):
    """An auditor withdraws a finding, with a reason, while the audit is in progress; it is kept
    and is not part of the report."""
    audit, actor = _recording(actor, audit, expected_revision)
    finding = _locked_finding(audit, finding)
    if finding.withdrawn_at is not None:
        raise ValidationError(FINDING_GONE)
    reason = _reason(reason)
    finding.withdrawn_at, finding.withdrawn_by = timezone.now(), actor
    finding.withdrawal_reason = reason
    finding.save(update_fields=["withdrawn_at", "withdrawn_by", "withdrawal_reason"])
    _save(audit)
    _event(
        actor,
        "internal_audit.finding_withdrawn",
        audit,
        before={"finding_id": finding.pk, "number": finding.number},
        reason=reason,
    )
    return finding


# ------------------------------------------------------------------------------ the report


def report_facts(audit, reader=None):
    """What the lead auditor's report signs, as the signing page shows it: the audit's plan as it
    stands, its auditors and their statements, its checklist with the answers, its findings (those
    withdrawn listed with the reason), and what was examined with the audit's files
    (examined_facts: a ticket only where `reader`, the signer, may open it). People by id and
    name, dates as YYYY-MM-DD and times in UTC."""
    auditors = live_auditors(audit).select_related("user").order_by("-is_lead", "added_at", "pk")
    questions = live_questions(audit).select_related("answered_by").order_by("number")
    findings = (
        Finding.objects.filter(audit=audit)
        .select_related("recorded_by", "withdrawn_by", "question")
        .order_by("number")
    )
    labels = dict(Answer.choices)
    # The manager and the team read now, not from the audit instance (which keeps what it read
    # first): a reading after the signing's holds sees a name changed before them.
    from accounts.models import User

    manager = User.objects.get(pk=audit.manager_id)
    team = Team.objects.get(pk=audit.team_id)
    return {
        "audit": {
            "id": audit.pk,
            "number": audit.number,
            "title": audit.title,
            "areas": audit.areas,
            "laboratory_id": audit.laboratory_id,
            "processes": audit.processes,
            "requirements": audit.requirements,
            "criteria": audit.criteria,
            "planned_from": day(audit.planned_from),
            "planned_to": day(audit.planned_to),
            "team": {"team_id": team.pk, "team_name": team.name},
            "manager": person(manager),
            "started_at": moment(audit.started_at),
        },
        "auditors": [
            {
                "person": person(row.user),
                "lead": row.is_lead,
                "stated_at": moment(row.stated_at),
                "in_team": bool(row.stated_in_team),
                "reason": row.statement_reason,
            }
            for row in auditors
        ],
        "questions": [
            {
                "number": question.number,
                "text": question.text,
                "reference": question.reference,
                "answer": labels.get(question.answer, ""),
                "note": question.note,
                "by": person(question.answered_by),
                "at": moment(question.answered_at),
            }
            for question in questions
        ],
        "findings": [
            {
                "code": finding_code(audit.number, finding.number),
                "statement": finding.statement,
                "class": finding.finding_class,
                "needs_action": finding.needs_action,
                "requirement": finding.requirement,
                "evidence": finding.evidence,
                "respond_by": day(finding.respond_by),
                "question": finding.question.number if finding.question_id else None,
                "by": person(finding.recorded_by),
                "at": moment(finding.recorded_at),
            }
            for finding in findings
            if finding.withdrawn_at is None
        ],
        "withdrawn": [
            {
                "code": finding_code(audit.number, finding.number),
                "statement": finding.statement,
                "reason": finding.withdrawal_reason,
                "by": person(finding.withdrawn_by),
                "at": moment(finding.withdrawn_at),
            }
            for finding in findings
            if finding.withdrawn_at is not None
        ],
        **examined_facts(audit, reader),
    }


def _hold_team(audit):
    """Hold the team responsible FOR SHARE until the signing commits, after the people it names:
    a new name for the team waits for the signature, and one committed before is read by what is
    read after this."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT id FROM {Team._meta.db_table} WHERE id = %s FOR SHARE", [audit.team_id]
        )


def sign_off_payload(sign_off):
    """What a signature's audit event records of it: the sign-off by id, with its meaning, the
    signer's roles, the time and the checksum."""
    return {
        "sign_off": sign_off.pk,
        "meaning": sign_off.meaning,
        "signer_roles": sign_off.signer_roles,
        "signed_at": sign_off.signed_at.isoformat(),
        "checksum": sign_off.checksum,
    }


def _signer(actor, password_hash):
    if password_hash is not None and actor.password != password_hash:
        raise ValidationError({"confirm_password": PASSWORD_CHANGED})


def _events(record):
    """Changes, including child events attributed to this record. Exports are separate."""
    prefix = "audit_programme." if isinstance(record, Programme) else "internal_audit."
    return AuditEvent.objects.filter(
        object_type=record._meta.label_lower, object_id=str(record.pk), action__startswith=prefix
    )


def contributors(audit):
    """Count past work as well as current work, including changes by former auditors.
    Following up a finding and naming a replacement manager do not write the report."""
    actors = _events(audit).exclude(
        action__in=(
            "internal_audit.manager_changed",
            "internal_audit.finding_opened",
            "internal_audit.finding_linked",
            "internal_audit.finding_unlinked",
            "internal_audit.finding_closed",
        )
    )
    return {
        audit.created_by_id,
        audit.started_by_id,
        *live_auditors(audit).values_list("user_id", flat=True),
        *actors.values_list("actor_id", flat=True),
    }


def prepared(audit):
    """Only a saved report for this exact audit revision is ready to sign. A subsequent
    change leaves the summary available for correction, but requires a fresh preparation."""
    return (
        bool(audit.summary)
        and _events(audit)
        .filter(
            action=PREPARED,
            after__revision=audit.revision,
            after__summary=audit.summary,
            actor_id__in=live_auditors(audit).filter(is_lead=True).values("user_id"),
        )
        .exists()
    )


def report_signer(user, audit):
    return user.pk != audit.manager_id and (
        is_supervisor(user) or (can_conduct(user) and is_lead(user, audit))
    )


def approval_refusal(user, audit):
    """Page hint only. The signing service enforces independence under lock."""
    if signing_policy.is_independent("audit_report") and user.pk in contributors(audit):
        return "A supervisor who did no work on this audit must sign the report."
    return ""


def _hold_report(audit, actor, facts):
    hold_people(facts, actor)
    _hold_team(audit)
    hold_links(examined_link_ids(audit))
    return held_signer(actor)


@acting_change
@history.change
def prepare_report(*, actor, audit, expected_revision, summary, reason="", shown_digest=None):
    """The lead saves the summary against this reading. Corrections retain the earlier text."""
    audit, actor = _lock(actor, audit, expected_revision)
    if refusal := report_refusal(audit):
        raise ValidationError(refusal)
    if not is_lead(actor, audit) or not can_conduct(actor):
        raise PermissionDenied(PREPARER)
    summary = _text(summary, "summary", "The summary and conclusions")
    reason = _reason(reason)
    actor = _hold_report(audit, actor, report_facts(audit, actor))
    if not can_conduct(actor):
        raise PermissionDenied(PREPARER)
    if shown_digest is not None and facts_digest(report_facts(audit, actor), actor) != shown_digest:
        raise ValidationError(SIGNED_CHANGED)
    before = {"summary": audit.summary, "revision": audit.revision}
    audit.summary = summary
    _save(audit)
    _event(
        actor,
        PREPARED,
        audit,
        before=before,
        after={"summary": summary, "revision": audit.revision},
        reason=reason,
    )
    return audit


def prepared_facts(audit, reader):
    return {**report_facts(audit, reader), "report": {"summary": audit.summary}}


@signing_attempt
@acting_change
@history.change(propagate_reason=True)
def sign_report(
    *,
    actor,
    audit,
    expected_revision,
    proof=None,
    password_hash=None,
    shown_digest=None,
    request_ref="",
    reason="",
):
    """Approve exactly the saved report. Only the lead or a supervisor may sign and the
    laboratory's independence rule excludes contributors by default."""
    audit, signer = _lock(actor, audit, expected_revision)
    if not report_signer(signer, audit):
        raise PermissionDenied(SIGNER)
    if refusal := report_refusal(audit):
        raise ValidationError(refusal)
    if not prepared(audit):
        raise ValidationError(PREPARE_FIRST)
    signer = _hold_report(audit, signer, report_facts(audit, signer))
    if not report_signer(signer, audit):
        raise PermissionDenied(SIGNER)
    _signer(signer, password_hash)
    facts = prepared_facts(audit, signer)
    if shown_digest is not None and facts_digest(facts, signer) != shown_digest:
        raise ValidationError(SIGNED_CHANGED)
    sign_off = signoffs.sign(
        signer=signer,
        meaning=SignOffMeaning.APPROVED,
        record_type=SIGNED_RECORD,
        record_id=audit.pk,
        facts=facts,
        request_ref=request_ref,
        kind="audit_report",
        record_revision=audit.revision,
        proof=proof,
        contributors=contributors(audit),
    )
    audit.status = AuditStatus.REPORTED
    audit.reported_at, audit.report_sign_off_id = sign_off.signed_at, sign_off.pk
    _save(audit)
    _event(
        signer,
        "internal_audit.report_signed",
        audit,
        before={"status": AuditStatus.IN_PROGRESS},
        after={"status": audit.status, "summary": audit.summary, **sign_off_payload(sign_off)},
    )
    return audit


def acknowledgement_facts(audit, report_sign_off, reader=None):
    """What the manager's acknowledgement signs: the report as it stands (report_facts, unchanged
    since it was signed except for names people have changed since and a withdrawal of a file
    since, a ticket only where `reader` may open it), its summary, and the report's sign-off by
    id, signer, time and checksum."""
    return {
        **report_facts(audit, reader),
        "report": {
            "summary": audit.summary,
            "sign_off_id": report_sign_off.pk,
            "signed_by": {"id": report_sign_off.signed_by_id, "name": report_sign_off.signer_name},
            "signed_at": moment(report_sign_off.signed_at),
            "checksum": report_sign_off.checksum,
        },
    }


def report_sign_off(audit):
    from core.models import SignOff

    if audit.report_sign_off_id is None:
        return None
    return SignOff.objects.filter(pk=audit.report_sign_off_id).first()


def signature_matches(audit, signature, *, acknowledgement=False):
    """Match stable facts only. The manager and evidence visibility may change after approval."""
    if not signature or not signoffs.intact(signature):
        return False
    kind, meaning, at = (
        ("audit_acknowledgement", SignOffMeaning.ACKNOWLEDGED, audit.acknowledged_at)
        if acknowledgement
        else ("audit_report", SignOffMeaning.APPROVED, audit.reported_at)
    )
    if (
        signature.record_type != SIGNED_RECORD
        or signature.record_id != audit.pk
        or signature.pk
        != (audit.acknowledgement_sign_off_id if acknowledgement else audit.report_sign_off_id)
        or signature.meaning != meaning
        or signature.signed_at != at
        or (signature.version >= 2 and signature.kind != kind)
    ):
        return False
    facts = signoffs.signed(signature).get("record")
    if not isinstance(facts, dict):
        return False
    target, report = facts.get("audit"), facts.get("report")
    return (
        isinstance(target, dict)
        and type(target.get("id")) is int
        and target["id"] == audit.pk
        and target.get("number") == audit.number
        # Before the field existed every audit concerned the whole organization.
        and target.get("laboratory_id") == audit.laboratory_id
        and (audit.laboratory_id is None or type(target.get("laboratory_id")) is int)
        and isinstance(report, dict)
        and report.get("summary") == audit.summary
        and (
            not acknowledgement
            or (
                signature.signed_by_id == audit.manager_id
                and type(report.get("sign_off_id")) is int
                and report["sign_off_id"] == audit.report_sign_off_id
            )
        )
    )


def independent_acknowledgement_refusal(user, audit):
    if signing_policy.is_independent("audit_acknowledgement") and user.pk in contributors(audit):
        return "The manager who acknowledges this report must be independent of the work."
    return ""


def acknowledge_refusal(user, audit):
    if audit.status != AuditStatus.REPORTED:
        return "The report is acknowledged once it is signed."
    if audit.acknowledged_at is not None:
        return "The report is acknowledged already."
    if audit.manager_id != getattr(user, "pk", None):
        return ACKNOWLEDGER
    return independent_acknowledgement_refusal(user, audit)


@signing_attempt
@acting_change
@history.change(propagate_reason=True)
def acknowledge(
    *,
    actor,
    audit,
    expected_revision,
    proof=None,
    password_hash=None,
    shown_digest=None,
    request_ref="",
    reason="",
):
    """The manager named on the audit acknowledges its signed report (meaning Acknowledged). The
    audit closes when every finding is closed."""
    audit, signer = _lock(actor, audit, expected_revision)
    if audit.status != AuditStatus.REPORTED or audit.acknowledged_at is not None:
        raise ValidationError(acknowledge_refusal(signer, audit) or ACKNOWLEDGER)
    if audit.manager_id != signer.pk:
        raise PermissionDenied(ACKNOWLEDGER)
    _signer(signer, password_hash)
    report = report_sign_off(audit)
    if not signature_matches(audit, report):
        raise ValidationError("The report signature does not match this audit.")
    signer = _hold_report(audit, signer, acknowledgement_facts(audit, report, signer))
    _signer(signer, password_hash)
    facts = acknowledgement_facts(audit, report, signer)
    if shown_digest is not None and facts_digest(facts, signer) != shown_digest:
        raise ValidationError(SIGNED_CHANGED)
    sign_off = signoffs.sign(
        signer=signer,
        meaning=SignOffMeaning.ACKNOWLEDGED,
        record_type=SIGNED_RECORD,
        record_id=audit.pk,
        facts=facts,
        request_ref=request_ref,
        kind="audit_acknowledgement",
        proof=proof,
        contributors=contributors(audit) | {report.signed_by_id},
        record_revision=audit.revision,
    )
    audit.acknowledged_at, audit.acknowledgement_sign_off_id = sign_off.signed_at, sign_off.pk
    _save(audit)
    _event(signer, "internal_audit.acknowledged", audit, after=sign_off_payload(sign_off))
    _close_if_done(signer, audit)
    return audit


def _close_if_done(actor, audit):
    """Close the audit once its report is acknowledged and every finding is closed."""
    if audit.status != AuditStatus.REPORTED or audit.acknowledged_at is None:
        return False
    if live_findings(audit).filter(closed_at__isnull=True).exists():
        return False
    audit.status = AuditStatus.CLOSED
    audit.closed_at = timezone.now()
    audit.save(update_fields=["status", "closed_at", "updated_at"])
    _event(
        actor,
        "internal_audit.closed",
        audit,
        before={"status": AuditStatus.REPORTED},
        after={"status": audit.status},
    )
    return True


# ------------------------------------------------------------------------------ follow-up


def _follow_up(actor, audit, expected_revision, finding, removing=False):
    """(audit, actor, finding) for linking or removing a record that answers a finding."""
    audit, actor = _lock(actor, audit, expected_revision)
    if audit.is_closed:
        raise ValidationError(CLOSED)
    if not can_follow_up(actor, audit):
        raise PermissionDenied(FOLLOWER)
    finding = _locked_finding(audit, finding)
    if refusal := follow_up_refusal(audit, finding, removing=removing):
        raise ValidationError(refusal)
    return audit, actor, finding


def link_payload(link):
    return {
        "finding_link_id": link.pk,
        "finding_id": link.finding_id,
        "nonconformance_id": link.nonconformance_id,
        "capa_id": link.capa_id,
    }


def _lock_nc_module(message=NC_OFF):
    """Hold the nonconformance module's switch, shared, until the change commits: refused, as a
    message on the audit's form (`message`), while it is off."""
    try:
        lock_enabled(NC_MODULE)
    except ModuleOff:
        raise ValidationError(message) from None


def _add_link(actor, audit, finding, *, nc=None, capa=None, opened=False):
    record = nc or capa
    if live_links(finding).filter(nonconformance=nc, capa=capa).exists():
        raise ValidationError({"number": f"{record.number} is already linked to this finding."})
    link = FindingLink(
        finding=finding, nonconformance=nc, capa=capa, opened_from_finding=opened, added_by=actor
    )
    try:
        with transaction.atomic():
            link.save()
    except IntegrityError as error:
        raise ValidationError(
            {"number": f"{record.number} is already linked to this finding."}
        ) from error
    _save(audit)
    _event(
        actor,
        "internal_audit.finding_opened" if opened else "internal_audit.finding_linked",
        audit,
        after={**link_payload(link), "number": record.number},
    )
    return link


def parse_number(raw):
    """("nonconformance" | "capa", stored number) for what was typed (NC-000123, nc-123,
    CAPA-000123, capa-123), or None."""
    from core.ids import whole_number

    text = (raw or "").strip().upper().replace(" ", "")
    for kind, prefix in (("capa", CAPA_PREFIX), ("nonconformance", NC_PREFIX)):
        if text.startswith(prefix):
            number = whole_number(text.removeprefix(prefix).lstrip("0"))
            return (kind, f"{prefix}{number:06d}") if number else None
    return None


@acting_change
@history.change(propagate_reason=True)
def link_record(*, actor, audit, expected_revision, finding, number, reason=""):
    """Link an existing nonconformance or CAPA, by its number, that answers a finding (audit staff
    or the manager named on the audit). Needs the nonconformance module on."""
    audit, actor, finding = _follow_up(actor, audit, expected_revision, finding)
    parsed = parse_number(number)
    if parsed is None:
        raise ValidationError({"number": "Enter a number such as NC-000123 or CAPA-000123."})
    _lock_nc_module()
    kind, stored = parsed
    model = Capa if kind == "capa" else Nonconformance
    record = model.objects.filter(number=stored).first()
    if record is None:
        raise ValidationError(
            {"number": f"No {'CAPA' if kind == 'capa' else 'nonconformance'} with that number."}
        )
    actor = _recheck(actor, lambda current: can_follow_up(current, audit), FOLLOWER)
    if kind == "capa":
        return _add_link(actor, audit, finding, capa=record)
    return _add_link(actor, audit, finding, nc=record)


@acting_change
@history.change
def unlink_record(*, actor, audit, expected_revision, link, reason):
    """Remove a record answering a finding, with a reason; the link is kept as removed."""
    locked_link = FindingLink.objects.filter(pk=getattr(link, "pk", link)).first()
    if locked_link is None:
        raise Http404("No such link.")
    audit, actor, finding = _follow_up(
        actor, audit, expected_revision, locked_link.finding_id, removing=True
    )
    # Records of the nonconformance module are linked and removed while it is on (core.modules: a
    # module that is off offers no action on its records).
    _lock_nc_module()
    link = (
        FindingLink.objects.select_for_update(of=("self",))
        .filter(pk=locked_link.pk, finding=finding, removed_at__isnull=True)
        .select_related("nonconformance", "capa")
        .first()
    )
    if link is None:
        raise ValidationError("This record is no longer linked to this finding.")
    reason = _reason(reason)
    link.removed_at, link.removed_by, link.removal_reason = timezone.now(), actor, reason
    link.save(update_fields=["removed_at", "removed_by", "removal_reason"])
    _save(audit)
    _event(
        actor,
        "internal_audit.finding_unlinked",
        audit,
        before={**link_payload(link), "number": (link.nonconformance or link.capa).number},
        reason=reason,
    )
    return link


@acting_change
@history.change(propagate_reason=True)
def open_nonconformance(
    *,
    actor,
    audit,
    expected_revision,
    finding,
    title,
    description,
    severity,
    area="",
    laboratory=quality.UNCHANGED,
    owner=None,
    reason="",
):
    """Open a nonconformance for a finding, from the audit: Audit finding as its source, linked to
    the finding. Who may open one, and choose its owner, is the nonconformance module's rule."""
    audit, actor, finding = _follow_up(actor, audit, expected_revision, finding)
    _lock_nc_module()
    nc = nc_services.raise_nonconformance(
        actor=actor,
        title=title,
        description=description,
        source=Source.AUDIT,
        laboratory=quality.active_laboratory(audit)
        if laboratory is quality.UNCHANGED
        else laboratory,
        severity=severity,
        area=area,
        owner=owner,
    )
    actor = _recheck(actor, lambda current: can_follow_up(current, audit), FOLLOWER)
    _add_link(actor, audit, finding, nc=nc, opened=True)
    return nc


@acting_change
@history.change(propagate_reason=True)
def open_capa(
    *,
    actor,
    audit,
    expected_revision,
    finding,
    title,
    problem,
    owner=None,
    laboratory=quality.UNCHANGED,
    reason="",
):
    """Open a CAPA for a finding, from the audit: Audit finding as what it was opened for, linked
    to the finding. A supervisor opens a CAPA (capa_services)."""
    audit, actor, finding = _follow_up(actor, audit, expected_revision, finding)
    _lock_nc_module()
    capa = capa_services.raise_capa(
        actor=actor,
        title=title,
        problem=problem,
        origin=CapaOrigin.AUDIT,
        owner=owner,
        laboratory=quality.active_laboratory(audit)
        if laboratory is quality.UNCHANGED
        else laboratory,
    )
    actor = _recheck(actor, lambda current: can_follow_up(current, audit), FOLLOWER)
    _add_link(actor, audit, finding, capa=capa, opened=True)
    return capa


@acting_change
@history.change(propagate_reason=True)
def close_finding(*, actor, audit, expected_revision, finding, note, reason=""):
    """Close a finding of a reported audit with what was carried out and how it was checked (an
    auditor named on it, or a supervisor, who is not its manager). The audit closes when this was
    its last open finding and its report is acknowledged."""
    audit, actor = _lock(actor, audit, expected_revision)
    if audit.is_closed:
        raise ValidationError(CLOSED)
    if not can_close_findings(actor, audit):
        raise PermissionDenied(CLOSER)
    finding = _locked_finding(audit, finding)
    if refusal := finding_close_refusal(audit, finding):
        raise ValidationError(refusal)
    note = _text(note, "note", "What was carried out and how it was checked")
    finding.closed_at, finding.closed_by, finding.closure_note = timezone.now(), actor, note
    finding.save(update_fields=["closed_at", "closed_by", "closure_note"])
    _save(audit)
    _event(
        actor,
        "internal_audit.finding_closed",
        audit,
        after={
            "finding_id": finding.pk,
            "number": finding.number,
            "note": note,
            "links": list(live_links(finding).values_list("pk", flat=True)),
        },
    )
    _close_if_done(actor, audit)
    return finding


# ------------------------------------------------------------------------------ finding classes


def _entries(text, field, label):
    entries = []
    for line in (text or "").splitlines():
        entry = " ".join(line.split())
        if not entry:
            continue
        if len(entry) > CLASS_LENGTH:
            raise ValidationError({field: f"{label}: {CLASS_LENGTH} characters at most each."})
        if entry.casefold() in {seen.casefold() for seen in entries}:
            raise ValidationError({field: f"{label}: {entry} is listed twice."})
        entries.append(entry)
    if len(entries) > CLASS_LIMIT:
        raise ValidationError({field: f"{label}: {CLASS_LIMIT} at most."})
    return entries


@acting_change
@history.change(propagate_reason=True)
def save_settings(*, actor, expected_revision, action_classes, other_classes, reason=""):
    """Save the laboratory's finding classes (a supervisor). A finding keeps the class it was
    recorded with."""
    require_staff(actor)
    lock_enabled(MODULE)
    actor = _current_actor(actor)
    if not is_supervisor(actor):
        raise PermissionDenied(SETTINGS_KEEPER)
    row = current_settings(lock=True)
    if expected_revision is None or row.revision != expected_revision:
        raise ValidationError(SETTINGS_STALE)
    history.track("audit-settings", row, created=row.revision == 0)
    action = _entries(action_classes, "action_classes", "Classes that need corrective action")
    other = _entries(other_classes, "other_classes", "Classes that need none")
    both = {entry.casefold() for entry in action} & {entry.casefold() for entry in other}
    if both:
        raise ValidationError(
            {"other_classes": "A class is in one list only: it needs corrective action or not."}
        )
    before = {"action_classes": row.action_classes, "other_classes": row.other_classes}
    if before == {"action_classes": action, "other_classes": other}:
        raise ValidationError("Change a class before saving.")
    actor = _recheck(actor, is_supervisor, SETTINGS_KEEPER)
    row.action_classes, row.other_classes = action, other
    row.revision += 1
    row.updated_by, row.updated_at = actor, timezone.now()
    row.save()
    record_event(
        actor=actor,
        action="internal_audit.classes_saved",
        obj=row,
        before=before,
        after={"action_classes": action, "other_classes": other},
    )
    return row


# ------------------------------------------------------------------------------ what was examined

DOCUMENTS_MODULE = "documents"
NC_OFF_EXAMINED = (
    "The nonconformance module is not in use: an administrator switches it on before a "
    "nonconformance or CAPA can be listed as examined or removed from the list."
)
DOCUMENTS_OFF = (
    "The controlled documents module is not in use: an administrator switches it on before a "
    "document can be listed as examined or removed from the list."
)
EXAMINED_GONE = "This record is no longer listed as examined."
FILE_WITHDRAWER = "A supervisor withdraws an audit's file."
NO_TICKET = "No ticket you can open has that number."
EXAMINED_NOTE_LIMIT = 1000
FILE_DESCRIPTION_LIMIT = 200
# What may be examined by its number (add_examined): a ticket, a nonconformance or CAPA, a
# controlled document. A record in another system is linked by link_examined_record.
BY_NUMBER = ("ticket", "quality", "document")


def examined_refusal(audit):
    """Why what was examined cannot be added or removed now ("" while the audit is in progress):
    the auditors record it during the audit, and the report signs it."""
    if audit.status == AuditStatus.IN_PROGRESS:
        return ""
    if audit.status == AuditStatus.PLANNED:
        return "What was examined is recorded once the audit has started."
    return CLOSED if audit.is_closed else PLAN_FROZEN


def _examining(actor, audit, expected_revision):
    """(audit, actor) for adding to or removing from what was examined: _recording's rule, with
    examined_refusal's message for an audit that is not in progress."""
    return _recording(actor, audit, expected_revision, refusal=examined_refusal)


def live_examined(audit):
    return ExaminedRecord.objects.filter(audit=audit, removed_at__isnull=True)


def _lock_documents_module():
    """Hold the controlled documents module's switch, shared, until the change commits: refused,
    as a message on the audit's form, while it is off."""
    try:
        lock_enabled(DOCUMENTS_MODULE)
    except ModuleOff:
        raise ValidationError(DOCUMENTS_OFF) from None


def ticket_number(raw):
    """The ticket number typed (REQ-000123, req-123 or 123) in its stored form, or None."""
    from core.ids import whole_number
    from desk.models import NUMBER_PREFIX as TICKET_PREFIX

    digits = (raw or "").strip().upper().replace(" ", "").removeprefix(TICKET_PREFIX)
    number = whole_number(digits.lstrip("0"))
    return f"{TICKET_PREFIX}{number:06d}" if number else None


def _held_ticket(actor, raw):
    """The ticket numbered `raw` that `actor` may open now, held FOR SHARE until the change
    commits, so a move to another team or category waits for it; any other number, and a ticket
    that left the actor's reach while the hold was awaited, gets the same answer (NO_TICKET)."""
    from desk.models import ServiceRequest
    from desk.selectors import staff_requests

    number = ticket_number(raw)
    scope = staff_requests(actor)
    found = scope.filter(number=number).values_list("pk", flat=True).first() if number else None
    if found is None:
        raise ValidationError({"number": NO_TICKET})
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT id FROM {ServiceRequest._meta.db_table} WHERE id = %s FOR SHARE", [found]
        )
    ticket = scope.filter(pk=found).first()
    if ticket is None:
        raise ValidationError({"number": NO_TICKET})
    return ticket


def _held_document(raw, day):
    """(document, version in effect on `day` or None): the controlled document numbered `raw` (in
    any letter case, as its number is unique), held FOR SHARE until the change commits, so which
    of its versions is in effect cannot change under this reading. Needs the documents module
    on."""
    from documents.models import Document
    from documents.selectors import in_effect

    number = " ".join((raw or "").split())
    if not number:
        raise ValidationError({"number": "Enter the document's number."})
    _lock_documents_module()
    found = Document.objects.filter(number__iexact=number).values_list("pk", flat=True).first()
    if found is None:
        raise ValidationError({"number": "No controlled document has that number."})
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT id FROM {Document._meta.db_table} WHERE id = %s FOR SHARE", [found])
    document = Document.objects.get(pk=found)
    version = in_effect(day).filter(document=document).order_by("-effective_from", "-pk").first()
    return document, version


def _quality_record(raw):
    """("nonconformance" | "capa", record) for the number typed; needs the nonconformance module."""
    parsed = parse_number(raw)
    if parsed is None:
        raise ValidationError({"number": "Enter a number such as NC-000123 or CAPA-000123."})
    _lock_nc_module(NC_OFF_EXAMINED)
    kind, stored = parsed
    model = Capa if kind == "capa" else Nonconformance
    record = model.objects.filter(number=stored).first()
    if record is None:
        raise ValidationError(
            {"number": f"No {'CAPA' if kind == 'capa' else 'nonconformance'} with that number."}
        )
    return kind, record


def examined_code(row):
    """How the change history and the report name a record examined: the ticket's, quality
    record's or document's number, or the record's type in another system (its identifier is
    shown from the link itself)."""
    if row.kind == ExaminedKind.TICKET:
        return row.request.number
    if row.kind == ExaminedKind.NONCONFORMANCE:
        return row.nonconformance.number
    if row.kind == ExaminedKind.CAPA:
        return row.capa.number
    if row.kind == ExaminedKind.DOCUMENT:
        return row.document.number
    return row.link.get_record_type_display()


def examined_payload(row):
    """What the change history keeps of a record examined: its id, kind and target by id (a
    record in another system by its link and record type), never the note, an identifier or a
    label."""
    payload = {"examined_id": row.pk, "kind": row.kind}
    if row.kind == ExaminedKind.TICKET:
        payload["request_id"] = row.request_id
    elif row.kind == ExaminedKind.NONCONFORMANCE:
        payload.update(nonconformance_id=row.nonconformance_id, number=row.nonconformance.number)
    elif row.kind == ExaminedKind.CAPA:
        payload.update(capa_id=row.capa_id, number=row.capa.number)
    elif row.kind == ExaminedKind.DOCUMENT:
        payload.update(
            document_id=row.document_id, version_id=row.version_id, number=row.document.number
        )
    else:
        payload.update(link=str(row.link_id), record_type=row.link.record_type)
    return payload


def _listed(column):
    field = "number" if column != "link" else "identifier"
    return {field: "This is listed as examined in this audit already."}


def _examined_note(note):
    return _text(note, "note", "The note", EXAMINED_NOTE_LIMIT, required=False)


@acting_change
@history.change(propagate_reason=True)
def add_examined(*, actor, audit, expected_revision, kind, number, note="", reason=""):
    """An auditor lists something examined in the audit, by its number, while it is in progress:
    a ticket they may open now (`kind` "ticket"), a nonconformance or CAPA ("quality"; needs that
    module), or a controlled document ("document"; needs that module), whose version in effect
    today is recorded with it. `note` says what was looked at."""
    audit, actor = _examining(actor, audit, expected_revision)
    if kind not in BY_NUMBER:
        raise ValidationError({"kind": "Choose what was examined."})
    note = _examined_note(note)
    # One reading of the clock: the row's time, and the laboratory's day whose version in effect
    # is recorded with a document.
    now = timezone.now()
    version = None
    if kind == "ticket":
        target = {"request": _held_ticket(actor, number)}
    elif kind == "quality":
        record_kind, record = _quality_record(number)
        target = {"capa" if record_kind == "capa" else "nonconformance": record}
    else:
        document, version = _held_document(
            number, timezone.localdate(now, timezone.get_default_timezone())
        )
        target = {"document": document}
    actor = _recheck(actor, lambda current: _may_examine(current, audit), AUDITOR)
    ((column, value),) = target.items()
    if live_examined(audit).filter(**{column: value}).exists():
        raise ValidationError(_listed(column))
    row = ExaminedRecord(
        audit=audit,
        kind=next(k for k, name in EXAMINED_TARGETS.items() if name == column),
        note=note,
        added_by=actor,
        added_at=now,
        version=version,
        **target,
    )
    return _store_examined(actor, audit, row, column)


def _store_examined(actor, audit, row, column):
    try:
        with transaction.atomic():
            row.save()
    except IntegrityError as error:
        raise ValidationError(_listed(column)) from error
    _save(audit)
    _event(actor, "internal_audit.examined_added", audit, after=examined_payload(row))
    return row


def _may_examine(user, audit):
    row = auditor_row(user, audit)
    return row is not None and row.stated_at is not None and can_conduct(user)


@acting_change
@history.change(propagate_reason=True)
def link_examined_record(
    *,
    actor,
    audit,
    expected_revision,
    system,
    record_type,
    identifier,
    identifier_scheme="",
    display_label="",
    url="",
    note="",
    only_new=False,
    reason="",
):
    """An auditor lists a record in one of the laboratory's other systems as examined, while the
    audit is in progress, reusing the link with the same system, record type, scheme and
    identifier, as a ticket's and a quality record's links do. Person-level records (patient,
    participant, donor) are refused, also by the database. `only_new` (the demonstration seed):
    refused unless this change creates the link, decided under the system's lock."""
    audit, actor = _examining(actor, audit, expected_revision)
    note = _examined_note(note)
    link, _created = quality_reference(
        actor,
        system=system,
        record_type=record_type,
        identifier=identifier,
        identifier_scheme=identifier_scheme,
        display_label=display_label,
        url=url,
    )
    if only_new and not _created:
        raise ValidationError({"identifier": "A link with this key exists already."})
    actor = _recheck(actor, lambda current: _may_examine(current, audit), AUDITOR)
    if live_examined(audit).filter(link=link).exists():
        raise ValidationError(_listed("link"))
    row = ExaminedRecord(
        audit=audit, kind=ExaminedKind.RECORD, link=link, note=note, added_by=actor
    )
    return _store_examined(actor, audit, row, "link")


@acting_change
@history.change
def remove_examined(*, actor, audit, expected_revision, examined, reason):
    """An auditor removes a record from what was examined, with a reason, while the audit is in
    progress; the row is kept with who removed it and why. A ticket only by someone who may open
    it now; a nonconformance, CAPA or document while its module is on."""
    from desk.selectors import staff_requests

    audit, actor = _examining(actor, audit, expected_revision)
    pk = getattr(examined, "pk", examined)
    kind = ExaminedRecord.objects.filter(pk=pk, audit=audit).values_list("kind", flat=True).first()
    if kind is None:
        raise Http404("No such record examined.")
    if kind in (ExaminedKind.NONCONFORMANCE, ExaminedKind.CAPA):
        _lock_nc_module(NC_OFF_EXAMINED)
    elif kind == ExaminedKind.DOCUMENT:
        _lock_documents_module()
    row = (
        ExaminedRecord.objects.select_for_update(of=("self",))
        .filter(pk=pk, audit=audit)
        .select_related("request", "nonconformance", "capa", "document", "link")
        .first()
    )
    if kind == ExaminedKind.TICKET and not staff_requests(actor).filter(pk=row.request_id).exists():
        raise Http404("No such record examined.")
    if row.removed_at is not None:
        raise ValidationError(EXAMINED_GONE)
    reason = _reason(reason)
    row.removed_at, row.removed_by, row.removal_reason = timezone.now(), actor, reason
    row.save(update_fields=["removed_at", "removed_by", "removal_reason"])
    _save(audit)
    _event(
        actor, "internal_audit.examined_removed", audit, before=examined_payload(row), reason=reason
    )
    return row


def file_payload(audit_file):
    """What the change history keeps of a file: its id, size, type and checksum, never its name,
    its description or its content."""
    return {
        "file_id": audit_file.pk,
        "size": audit_file.size,
        "content_type": audit_file.content_type,
        "sha256": audit_file.sha256,
    }


@acting_change
@history.change(propagate_reason=True)
def add_files(*, actor, audit, expected_revision, description, files, reason=""):
    """An auditor adds one or more files to what was examined, with one description, in one
    change, while the audit is in progress. `files` are attachments.inspection.Inspected; their
    bytes are inspected again here under the limits in force, and the result is what is stored."""
    audit, actor = _examining(actor, audit, expected_revision)
    description = _text(description, "description", "A description", FILE_DESCRIPTION_LIMIT)
    files = check_batch(files)
    if not files:
        raise ValidationError({"files": "Choose at least one file."})
    stored = []
    for item in files:
        audit_file = AuditFile.objects.create(
            audit=audit,
            description=description,
            original_name=item.name,
            extension=item.extension,
            content_type=item.content_type,
            size=item.size,
            sha256=item.sha256,
            added_by=actor,
        )
        AuditFileBlob.objects.create(file=audit_file, data=item.data)
        scanning.register(audit_file)
        _event(actor, "internal_audit.file_added", audit, after=file_payload(audit_file))
        stored.append(audit_file)
    _save(audit)
    return stored


@acting_change
@history.change
def withdraw_file(*, actor, audit, expected_revision, audit_file, reason):
    """A supervisor withdraws one of an audit's files, with a reason, whatever the audit's state
    (a file that should not have been added, such as one that names a patient). It stays listed,
    labelled, with the reason; only a supervisor can still download it."""
    audit, actor = _lock(actor, audit, expected_revision)
    if not is_supervisor(actor):
        raise PermissionDenied(FILE_WITHDRAWER)
    locked = (
        AuditFile.objects.select_for_update()
        .filter(pk=getattr(audit_file, "pk", audit_file), audit=audit)
        .first()
    )
    if locked is None:
        raise Http404("No such file.")
    if locked.withdrawn_at is not None:
        raise ValidationError("This file was already withdrawn.")
    locked.withdrawn_at, locked.withdrawn_by = timezone.now(), actor
    locked.withdrawal_reason = _reason(reason)
    locked.save(update_fields=["withdrawn_at", "withdrawn_by", "withdrawal_reason"])
    _save(audit)
    _event(
        actor,
        "internal_audit.file_withdrawn",
        audit,
        before={**file_payload(locked), "withdrawn": False},
        after={**file_payload(locked), "withdrawn": True},
        reason=locked.withdrawal_reason,
    )
    return locked


def examined_facts(audit, reader):
    """What a report signs of what was examined: each record listed now, oldest first (a ticket
    only where `reader` may open it now; none without a reader), and every file of the audit,
    withdrawn ones marked. Numbers, never a title or subject that can change; a record in another
    system with its system, type, scheme, identifier and label (held by the signing)."""
    from desk.selectors import staff_requests

    rows = list(
        live_examined(audit)
        .select_related(
            "request", "nonconformance", "capa", "document", "version", "link", "link__system"
        )
        .select_related("added_by")
        .order_by("added_at", "pk")
    )
    tickets = [row.request_id for row in rows if row.kind == ExaminedKind.TICKET]
    readable = (
        set(staff_requests(reader).filter(pk__in=tickets).values_list("pk", flat=True))
        if tickets and reader is not None
        else set()
    )
    labels = dict(ExaminedKind.choices)
    examined = []
    for row in rows:
        if row.kind == ExaminedKind.TICKET and row.request_id not in readable:
            continue
        item = {
            "kind": labels[row.kind],
            "number": "" if row.kind == ExaminedKind.RECORD else examined_code(row),
            "version": row.version.label if row.version_id else "",
            "record": None,
            "note": row.note,
            "by": person(row.added_by),
            "at": moment(row.added_at),
        }
        if row.kind == ExaminedKind.RECORD:
            item["record"] = {
                "system": row.link.system.name,
                "record_type": row.link.get_record_type_display(),
                "scheme": row.link.identifier_scheme,
                "identifier": row.link.identifier,
                "label": row.link.display_label,
            }
        examined.append(item)
    files = [
        {
            "id": row.pk,
            "description": row.description,
            "name": row.original_name,
            "size": row.size,
            "sha256": row.sha256,
            "withdrawn": row.withdrawn_at is not None,
        }
        for row in AuditFile.objects.filter(audit=audit).order_by("added_at", "pk")
    ]
    return {"examined": examined, "files": files}


def examined_link_ids(audit):
    """The records in other systems listed as examined now (links.ExternalRecordLink ids), which a
    signing holds with their systems (nonconformance.signing.hold_links)."""
    return list(live_examined(audit).filter(link__isnull=False).values_list("link_id", flat=True))
