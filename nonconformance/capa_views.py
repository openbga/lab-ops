"""Staff pages of CAPAs (corrective and preventive actions) in the nonconformance module: the two
lists, the CAPA page and its forms, the laboratory's CAPA lists, and from a nonconformance's page
opening a CAPA and recording its CAPA decision.

As on the nonconformance pages (views), every view starts from capa_selectors (staff only; 404
while the module is off) and every change goes through capa_services, which checks the role, the
CAPA's state and its revision again under lock. A page and its forms are drawn from one reading
(core.concurrency.one_reading): each form posts the revision of the CAPA (or nonconformance) the
page showed, and a refused save shows the service's message with the input kept. What a person
types in a form is kept across a session limit as on the nonconformance pages (accounts.kept),
under a key naming the form and the CAPA ("capa-12-plan-submit"); the approval's password never
is. Messages are fixed text and saving redirects to the CAPA's address only.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import NON_FIELD_ERRORS, PermissionDenied, ValidationError
from django.db.models import Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from accounts import kept
from attachments.downloads import file_response
from core import access
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lists import list_response
from core.models import AuditEvent
from desk.forms import person_name
from desk.permissions import is_supervisor
from links.models import RecordType
from locations.quality import active_laboratory, filter_laboratory

from . import capa_selectors, capa_services, recurrence, selectors
from . import services as nc_services
from .capa_forms import (
    SHOW_DECIDE_MINE,
    SHOW_EXTENSION,
    SHOW_TO_VERIFY,
    SHOW_VERIFY_MINE,
    STATUS_MOVES_TO,
    ApprovePlanForm,
    AskExtensionForm,
    CapaActionFilter,
    CapaActionForm,
    CapaCreateForm,
    CapaDecisionForm,
    CapaDetailsForm,
    CapaFilter,
    CapaOwnerForm,
    CapaStatusForm,
    CloseForm,
    DecideExtensionForm,
    EffectivenessForm,
    EvidenceFilesForm,
    EvidenceRecordForm,
    FinishCapaActionForm,
    InvestigationForm,
    LinkNonconformanceForm,
    OpenFromNonconformanceForm,
    PlanCheckForm,
    ReasonForm,
    RejectPlanForm,
    SettingsForm,
    SubmitPlanForm,
    UnlinkForm,
    VerifyCapaActionForm,
    WithdrawEvidenceForm,
)
from .forms import (
    NO_PATIENT_DATA,
    NO_PATIENT_FILES,
    SHOW_CLOSED,
    SHOW_MINE,
    SHOW_OPEN,
    SHOW_OVERDUE,
)
from .models import (
    CAPA_PREFIX,
    FINISHED_STATES,
    CapaAction,
    CapaActionExtension,
    CapaActionKind,
    CapaActionState,
    CapaEffectiveness,
    CapaEvidenceDownload,
    CapaEvidenceFile,
    CapaEvidenceLink,
    CapaLink,
    CapaOrigin,
    CapaStatus,
    ExtensionState,
    Nonconformance,
    RecurrenceDecision,
)
from .views import (
    Closing,
    _closing_response,
    _drawn_in_reading,
    _errors,
    _file_scans,
    _form_response,
    _nc_number,
    _no_systems,
    _posted_earlier,
    _rank,
    _record_or_404,
    _revision,
    _still_staff,
    _take,
    _typed_earlier,
)

LIST_TITLE = "CAPAs"
ACTIONS_TITLE = "CAPA actions"
STATUS_ORDER = [
    CapaStatus.OPEN,
    CapaStatus.INVESTIGATING,
    CapaStatus.PLAN_APPROVAL,
    CapaStatus.IMPLEMENTING,
    CapaStatus.EFFECTIVENESS_CHECK,
    CapaStatus.CLOSED,
]
WORK_REFUSAL = capa_services.WORK
NO_CAPA = "No CAPA with that number."
NO_RECORD = "No nonconformance with that number."
TEMPLATE = "nonconformance/capa_form.html"


def _capa_or_404(user, pk):
    """The CAPA, read once for the page and its form (404 while the module is off)."""
    capa = (
        capa_selectors.staff_capas(user)
        .select_related("laboratory", "owner", "raised_by", "closed_by", "effectiveness_checked_by")
        .filter(pk=pk)
        .first()
    )
    if capa is None:
        raise Http404("No such CAPA.")
    return capa


def _capa_url(capa):
    return reverse("nonconformance:capa-detail", args=[capa.pk])


def _crumbs(capa, title):
    return [
        (LIST_TITLE, reverse("nonconformance:capa-list")),
        (capa.number, _capa_url(capa)),
        (title, None),
    ]


def _key(*parts):
    """The key what a session limit keeps of a form is kept under (accounts.kept): the form and
    the records it belongs to, by id ("capa-12-edit"). No record content."""
    return "-".join(["capa", *(str(part) for part in parts)])


def _closed(capa):
    return capa_services.CLOSED if capa.is_closed else ""


def _form(request, capa, form, *, title, extra=None, **kwargs):
    """One form of the CAPA page (views._form_response, with the CAPA's address, stale message,
    breadcrumbs and template)."""

    def base():
        return {"capa": capa, "cancel_url": _capa_url(capa), "crumbs": _crumbs(capa, title)}

    def drawn():
        values = extra() if callable(extra) else (extra or {})
        return {**base(), **values}

    kwargs.setdefault("template", TEMPLATE)
    return _form_response(
        request,
        capa,
        form,
        title=title,
        url=_capa_url(capa),
        stale=capa_services.STALE,
        extra=drawn,
        base=base,
        **kwargs,
    )


def _capa_number(raw):
    """The CAPA number typed (CAPA-000123, capa-123 or 123) in its stored form, or None."""
    digits = (raw or "").strip().upper().removeprefix(CAPA_PREFIX).lstrip("0")
    number = whole_number(digits)
    return f"{CAPA_PREFIX}{number:06d}" if number else None


def _unknown(request, record, field, message, stale):
    """The refusal of a number that names no record the reader may read; drawn from an earlier
    reading, it says so too (correcting the number alone cannot make it saveable)."""
    extra = {NON_FIELD_ERRORS: [stale]} if _posted_earlier(request, record.revision) else {}
    return ValidationError({field: message, **extra})


# ------------------------------------------------------------------------------ lists

CAPA_COLUMNS = {
    "laboratory": "laboratory__name",
    "number": "pk",
    "title": "title",
    "status": "status_rank",
    "origin": "origin",
    "owner": "owner__first_name",
    "raised_at": "raised_at",
    "overdue": "has_overdue_actions",
}


def _capa_refine(user, today):
    def refine(queryset, cleaned):
        queryset = filter_laboratory(queryset, cleaned.get("laboratory"))
        show = cleaned.get("show") or SHOW_OPEN
        if show == SHOW_OPEN:
            return capa_selectors.active(queryset)
        if show == SHOW_MINE:
            return capa_selectors.mine(capa_selectors.active(queryset), user)
        if show == SHOW_OVERDUE:
            return capa_selectors.overdue(capa_selectors.active(queryset), today)
        if show == SHOW_CLOSED:
            return queryset.filter(status=CapaStatus.CLOSED)
        return queryset

    return refine


def capa_list_query(user, today):
    capas = (
        capa_selectors.with_action_flags(capa_selectors.staff_capas(user), today)
        .select_related("owner", "laboratory")
        .annotate(status_rank=_rank("status", STATUS_ORDER))
    )
    return {
        "queryset": capas,
        "form_class": CapaFilter,
        "search_fields": ("number", "title"),
        "filter_fields": {"status": "status", "origin": "origin"},
        "refine": _capa_refine(user, today),
    }


@login_required
def capa_list(request):
    user = request.user
    return list_response(
        request,
        **capa_list_query(user, selectors.laboratory_today()),
        columns=CAPA_COLUMNS,
        default_sort="-raised_at",
        template="nonconformance/capa_list.html",
        title=LIST_TITLE,
        inline=("show", "status"),
        more=("origin", "laboratory"),
        placeholder="Number or title",
        extra={
            "can_open": is_supervisor(user),
            "has_any": capa_selectors.staff_capas(user).exists(),
        },
    )


ACTION_COLUMNS = {
    "laboratory": "capa__laboratory__name",
    "number": "capa_id",
    "kind": "kind",
    "description": "description",
    "owner": "owner__first_name",
    "due_on": "due_on",
    "state": "state",
}


def _action_refine(user, today=None):
    def refine(queryset, cleaned):
        queryset = filter_laboratory(queryset, cleaned.get("laboratory"), field="capa__laboratory")
        show = cleaned.get("show") or SHOW_OPEN
        if show == SHOW_OPEN:
            return queryset.filter(state=CapaActionState.OPEN)
        if show == SHOW_MINE:
            return queryset.filter(
                state__in=(CapaActionState.PLANNED, CapaActionState.OPEN), owner=user
            )
        if show == SHOW_OVERDUE:
            return capa_selectors.overdue_actions(queryset, today)
        if show == SHOW_TO_VERIFY:
            return capa_selectors.to_verify(queryset)
        if show == SHOW_VERIFY_MINE:
            return capa_selectors.for_verification(queryset, user)
        if show == SHOW_DECIDE_MINE:
            return capa_selectors.for_extension_decision(queryset, user)
        if show == SHOW_EXTENSION:
            return capa_selectors.extension_waiting(queryset)
        return queryset

    return refine


def action_list_query(user, today=None):
    """The CAPA actions list's query for `user`, as its page passes it to list_response and a
    dashboard row to core.lists.list_rows. `today`: the laboratory's day its Overdue view counts
    by, the one the page's due pills are drawn with."""
    return {
        "queryset": capa_selectors.with_waiting_extension(
            capa_selectors.staff_actions(user).select_related("capa__laboratory", "owner")
        ),
        "form_class": CapaActionFilter,
        "search_fields": ("capa__number", "description"),
        "filter_fields": {"state": "state", "kind": "kind"},
        "refine": _action_refine(user, today),
    }


@login_required
def capa_action_list(request):
    user = request.user
    today = selectors.laboratory_today()  # one day for the Overdue view and the due pills
    return list_response(
        request,
        **action_list_query(user, today),
        columns=ACTION_COLUMNS,
        default_sort="due_on",
        template="nonconformance/capa_action_list.html",
        title=ACTIONS_TITLE,
        inline=("show", "state"),
        more=("kind", "laboratory"),
        placeholder="CAPA number or action",
        extra={
            "today": today,
            "can_open": is_supervisor(user),
            "has_any": capa_selectors.staff_actions(user).exists(),
        },
    )


# ------------------------------------------------------------------------------ the CAPA page

HISTORY_TITLES = {
    "capa.raised": "Opened",
    "capa.updated": "Details edited",
    "capa.owner_changed": "Owner changed",
    "capa.investigation_recorded": "Investigation recorded",
    "capa.status_changed": "Status changed",
    "capa.plan_submitted": "Plan sent for approval",
    "capa.plan_rejected": "Plan rejected",
    "capa.plan_returned": "Plan returned for changes",
    "capa.plan_approved": "Plan approved and signed",
    "capa.check_planned": "Effectiveness check planned",
    "capa.effectiveness_recorded": "Effectiveness check recorded",
    "capa.closed": "Closed",
    "capa.reopened": "Reopened",
    "capa.nonconformance_linked": "Nonconformance linked",
    "capa.nonconformance_unlinked": "Linked nonconformance removed",
    "capa.trend_linked": "Trend linked",
    "capa.recurrence_watch_started": "Recurrence watch started",
    "capa.recurrence_watch_ended": "Recurrence watch ended by the reopening",
    "capa.possible_recurrence": "Possible recurrence marked",
    "capa.recurrence_decided": "Recurrence decision recorded",
    "capa_action.added": "Action added to the plan",
    "capa_action.updated": "Action changed",
    "capa_action.removed": "Action removed from the plan",
    "capa_action.opened": "Action opened by the approval",
    "capa_action.done": "Action marked done",
    "capa_action.verified": "Action verified",
    "capa_action.not_verified": "Action not verified: returned to its person",
    "capa_action.extension_asked": "More time asked for",
    "capa_action.extension_granted": "More time granted",
    "capa_action.extension_refused": "More time refused",
    "capa_action.extension_lapsed": "Request for more time lapsed",
    "capa_action.evidence_added": "Evidence file added",
    "capa_action.evidence_withdrawn": "Evidence file withdrawn",
    "capa_action.record_linked": "Record linked as evidence",
    "capa_action.record_unlinked": "Evidence record removed",
}
CODED = {
    "status": ("Status", dict(CapaStatus.choices)),
    "state": ("Action status", dict(CapaActionState.choices)),
    "origin": ("Opened for", dict(CapaOrigin.choices)),
    "kind": ("Kind", dict(CapaActionKind.choices)),
    "effectiveness": ("Effectiveness", dict(CapaEffectiveness.choices)),
    "risk_level": ("Risk", {}),
    "root_cause_method": ("Method", {}),
    "due_on": ("Due date", {}),
    "check_from": ("Check from", {}),
    "extension": ("More time", dict(ExtensionState.choices)),
}
PEOPLE = {"owner": "Owner"}  # an action's own person is its "owner" too: named Person there
LINK_EVENTS = ("capa.nonconformance_linked", "capa.nonconformance_unlinked")
RECORD_EVENTS = ("capa_action.record_linked", "capa_action.record_unlinked")


def _coded(names, value):
    if value in ("", None):
        return "Not recorded"
    return names.get(value, value)


def _history(capa, actions, visible_trends):
    """The CAPA's audit events and those of its actions, oldest first, as history items: coded
    values only, never the stored text."""
    from accounts.models import User

    events = list(
        AuditEvent.objects.filter(
            Q(object_type="nonconformance.capa", object_id=str(capa.pk))
            | Q(
                object_type="nonconformance.capaaction",
                object_id__in=[str(action.pk) for action in actions],
            )
        )
        .select_related("actor")
        .order_by("occurred_at", "pk")
    )
    person_ids = {
        data.get(key)
        for event in events
        for data in (event.before or {}, event.after or {})
        for key in PEOPLE
        if data.get(key)
    }
    people = {user.pk: person_name(user) for user in User.objects.filter(pk__in=person_ids)}
    nc_ids = {
        (event.after or event.before or {}).get("nonconformance_id")
        for event in events
        if event.action in LINK_EVENTS
    }
    numbers = dict(
        Nonconformance.objects.filter(pk__in=[i for i in nc_ids if i]).values_list("pk", "number")
    )
    items = []
    for event in events:
        before, after = event.before or {}, event.after or {}
        changes = []
        if before:
            for key, (label, names) in CODED.items():
                if key in after and before.get(key) != after[key]:
                    changes.append(
                        (label, _coded(names, before.get(key)), _coded(names, after[key]))
                    )
            on_action = event.object_type == "nonconformance.capaaction"
            for key, label in PEOPLE.items():
                if key in after and before.get(key) != after[key]:
                    old = people.get(before.get(key), "Nobody")
                    label = "Person" if on_action else label
                    changes.append((label, old, people.get(after[key], "Nobody")))
        detail = ""
        if event.action in LINK_EVENTS:
            detail = numbers.get((after or before).get("nonconformance_id"), "")
        elif event.action == "capa.trend_linked":
            # The CAPA keeps its history, but the link names only an openable trend.
            detail = visible_trends.get(after.get("trend_id"), "")
        elif event.action == "capa.recurrence_watch_started":
            detail = f"{after.get('period_days', '')} days, to {after.get('ends_on', '')}"
        elif event.action in ("capa.possible_recurrence", "capa.recurrence_decided"):
            detail = str(after.get("nonconformance_number", ""))
            decision = dict(RecurrenceDecision.choices).get(after.get("decision"), "")
            detail = f"{detail}: {decision}" if decision else detail
        elif event.action == "capa.plan_approved":
            detail = f"Revision {after.get('approved_revision', '')}"
        elif event.action == "capa.closed" and type(after.get("closing")) is int:
            detail = f"Signed closing {after['closing']}"
        elif event.action == "capa.effectiveness_recorded" and type(after.get("check")) is int:
            result = dict(CapaEffectiveness.choices).get(after.get("result"), "")
            detail = f"Check {after['check']}: {result}" if result else f"Check {after['check']}"
        elif event.action.startswith("capa_action.extension_"):
            values = after or before
            detail = (
                f"Due {values.get('asked_due_on', '')}, asked for {values.get('new_due_on', '')}"
            )
        elif event.object_type == "nonconformance.capaaction":
            values = after or before
            kind = dict(CapaActionKind.choices).get(values.get("kind"), "")
            detail = f"{kind} due {values.get('due_on', '')}".strip()
            if event.action in RECORD_EVENTS:
                # The kind of record linked or removed, never its identifier or label.
                record_type = dict(RecordType.choices).get(values.get("record_type"), "")
                detail = f"{detail}, {record_type}" if record_type else detail
        # Keep the short timeline free of check notes and restricted trend details.
        reason = event.reason
        if event.action in ("capa_action.done", "capa.effectiveness_recorded") or (
            event.action == "capa.trend_linked" and not detail
        ):
            reason = ""
        items.append(
            {
                "title": HISTORY_TITLES.get(event.action, event.action),
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": reason,
                "changes": changes,
                "detail": detail,
            }
        )
    return items


def _action_controls(capa, action, *, may_open_change):
    """The changes the reader may make to one action of the plan now, as (label, address): one
    shows as a button, several in a menu for the owner or a supervisor. An action's own person who
    does not work the CAPA has at most Mark done and Ask for more time, shown as buttons, which
    open without script."""
    args = (capa.pk, action.pk)
    controls = []
    if action.can_verify:
        controls.append(("Verify", reverse("nonconformance:capa-action-verify", args=args)))
    if action.can_finish:
        controls.append(("Mark done", reverse("nonconformance:capa-action-done", args=args)))
    if action.can_decide:
        decide = reverse("nonconformance:capa-extension-decide", args=(capa.pk, action.waiting.pk))
        controls.append(("Decide on more time", decide))
    if action.can_ask:
        extend = reverse("nonconformance:capa-action-extend", args=args)
        controls.append(("Ask for more time", extend))
    if may_open_change:
        controls.append(("Open change record", reverse("documents:changes:from-action", args=args)))
    if action.can_change:
        controls.append(("Change action", reverse("nonconformance:capa-action-edit", args=args)))
        controls.append(("Remove action", reverse("nonconformance:capa-action-remove", args=args)))
    return controls


def _plan_state(capa, failed=None):
    """How the plan stands, as the page says it. `failed` is the check that found the approved
    revision not effective (capa_services.failed_check), from the same reading."""
    if capa.status == CapaStatus.PLAN_APPROVAL:
        return "Waiting for approval"
    if not capa.approved_revision:
        return "Not approved yet"
    if capa.plan_changed:
        return f"Changed since revision {capa.approved_revision} was approved"
    if failed is not None:
        return (
            f"Revision {capa.approved_revision} approved, found not effective: a new revision "
            "is needed"
        )
    return f"Revision {capa.approved_revision} approved"


@login_required
def capa_detail(request, pk):
    """The CAPA page, drawn in one reading (core.concurrency.one_reading) with the account read in
    it: the CAPA, its plan, its approvals, its linked nonconformances, its history and what the
    reader may do, all from one moment."""
    with one_reading():
        reading_account(request)
        return _detail_page(request, pk)


def _detail_page(request, pk):
    user = request.user
    capa = _capa_or_404(user, pk)
    actions = list(
        capa.actions.select_related(
            "owner", "finished_by", "removed_by", "verified_by", "returned_by"
        )
    )
    extensions = list(capa_selectors.extensions_of(capa))
    today = timezone.localdate()
    # The trends this CAPA was opened for or linked to (nonconformance.trends).
    from .trends import staff_trends

    trends = list(
        staff_trends(user)
        .filter(capa=capa)
        .select_related("decided_by")
        .order_by("reached_at", "pk")
    )
    # The audit findings it answers, while the internal audits module is on.
    from internal_audits import assessment_links
    from internal_audits.selectors import answering_links

    audit_findings = answering_links(request, capa=capa)
    external_findings = assessment_links.answering_links(request, capa=capa)
    from documents.changes import origin as change_origin

    change_records = change_origin.records_for(user, capa)
    may_open_changes = change_records is not None
    change_records = list(change_records) if may_open_changes else []
    # Its recurrence watches and the records they marked (nonconformance.recurrence).
    watches = list(recurrence.watches_of(capa).select_related("closing", "ended_by"))
    marks = list(recurrence.marks_of_capa(capa))
    may_decide = recurrence.can_decide(user, capa)
    for mark in marks:
        mark.can_decide = mark.is_waiting and may_decide
    for watch in watches:
        # Its days as counted at closing, in the zone it was counted in.
        watch.last_day = watch.ended_on()
        watch.in_force = recurrence.in_force(watch, timezone.now())
    closed = capa.is_closed
    work = not closed and capa_services.can_work(user, capa)
    supervisor = is_supervisor(user)
    plan_refusal = capa_services.plan_refusal(capa)
    plan_open = work and not plan_refusal
    unfinished = [a for a in actions if a.state in capa_selectors.UNFINISHED]
    live = [a for a in actions if a.state != CapaActionState.REMOVED]
    open_actions = [a for a in actions if a.state == CapaActionState.OPEN]
    overdue_count = sum(1 for action in open_actions if action.due_on < today)
    unverified = [a for a in actions if a.state == CapaActionState.DONE]
    by_action = {}
    for extension in reversed(extensions):  # oldest first
        by_action.setdefault(extension.action_id, []).append(extension)
    evidence = capa_selectors.evidence_of(capa)
    for action in actions:
        action.attached_files, action.linked_records = evidence.get(action.pk, ([], []))
        action.can_add_evidence = (
            not closed
            and not capa_services.evidence_refusal(capa, action)
            and capa_services.can_add_evidence(user, capa, action)
        )
        changeable = action.state in (CapaActionState.PLANNED, CapaActionState.OPEN)
        action.can_change = plan_open and changeable
        is_open = not closed and action.state == CapaActionState.OPEN
        action.can_finish = is_open and capa_services.can_finish_action(user, capa, action)
        own = by_action.get(action.pk, [])
        granted = [row for row in own if row.state == ExtensionState.GRANTED]
        action.extension_count = len(granted)
        action.first_due_on = granted[0].due_on_before if granted else None
        action.waiting = next((row for row in own if row.state == ExtensionState.ASKED), None)
        action.can_ask = (
            is_open
            and action.waiting is None
            and capa_services.can_ask_extension(user, capa, action)
        )
        action.can_decide = bool(
            action.waiting
            and supervisor
            and not capa_services.decide_refusal(user, capa, action.waiting)
        )
        action.can_verify = (
            work
            and action.state == CapaActionState.DONE
            and not capa_services.verify_refusal(user, capa, action)
        )
        action.controls = _action_controls(
            capa, action, may_open_change=may_open_changes and change_origin.can_start(capa, action)
        )
    for extension in extensions:
        extension.can_decide = (
            supervisor
            and not closed
            and extension.state == ExtensionState.ASKED
            and not capa_services.decide_refusal(user, capa, extension)
        )
    # The Evidence panel: every action that has evidence or could (open, waiting for
    # verification or verified), in the plan's order.
    evidenced = [
        action
        for action in actions
        if action.attached_files
        or action.linked_records
        or action.state in (CapaActionState.OPEN, *FINISHED_STATES)
    ]
    evidence_count = sum(
        len(action.attached_files) + len(action.linked_records) for action in actions
    )
    links = list(capa_selectors.linked_nonconformances(capa))
    references = list(capa_selectors.nonconformance_records(capa)) if links else []
    approvals = capa_selectors.approvals(capa)
    decisions = capa_selectors.signed_decisions(capa)
    verified = {
        row.action_id: row.sign_off
        for row in decisions
        if row.intact and row.action_id and row.signed["result"] == "verified"
    }
    for action in actions:
        action.signature = verified.get(action.pk)
    closings = capa_selectors.closings(capa)
    checks = list(capa_selectors.checks_of(capa))
    # The latest check when not effective, and when it is of the revision approved now: from the
    # rows read above, in this reading.
    latest = checks[-1] if checks else None
    failure = latest if latest and latest.result == CapaEffectiveness.NOT_EFFECTIVE else None
    failed = failure if failure and failure.plan_revision == capa.approved_revision else None
    submit_refusal = capa_services.submit_refusal(capa, len(live), failure) if work else ""
    close_refusal = (
        capa_services.close_refusal(user, capa, len(unfinished), len(unverified))
        if supervisor and not closed
        else ""
    )
    can_close = supervisor and not closed and not close_refusal
    waiting = supervisor and capa.status == CapaStatus.PLAN_APPROVAL
    approve_refusal = (
        capa_services.approve_refusal(user, capa, len(live), failure) if waiting else ""
    )
    can_approve = waiting and not approve_refusal
    effectiveness_refusal = capa_services.effectiveness_refusal(
        capa, len(unfinished), len(unverified), failed
    )
    in_check = capa.status == CapaStatus.EFFECTIVENESS_CHECK
    check_refusal = (
        capa_services.check_refusal(capa, len(unfinished), len(unverified), failed, today)
        if work
        else ""
    )
    can_check = work and not check_refusal
    if closed:
        next_step = "reopen" if supervisor else ""
    elif can_close:
        next_step = "close"
    elif waiting:
        next_step = "approve"
    elif can_check and capa.effectiveness != CapaEffectiveness.EFFECTIVE:
        next_step = "effectiveness"
    elif work and capa.status == CapaStatus.IMPLEMENTING and not effectiveness_refusal:
        next_step = "status"
    elif work and not submit_refusal:
        next_step = "submit"
    elif plan_open and submit_refusal == capa_services.check_plan_refusal(capa, failure):
        # Everything else is ready to send: the check is what the plan waits for.
        next_step = "check"
    elif work and capa.status == CapaStatus.OPEN:
        next_step = "status"
    else:
        next_step = ""
    toc = [
        ("details-heading", "Details"),
        ("investigation-heading", "Investigation"),
        ("nonconformances-heading", f"Nonconformances ({len(links)})"),
        *(
            [("references-heading", f"Records on nonconformances ({len(references)})")]
            if references
            else []
        ),
        *([("trends-heading", f"Trends ({len(trends)})")] if trends else []),
        *(
            [("audit-findings-heading", f"Audit findings ({len(audit_findings)})")]
            if audit_findings
            else []
        ),
        *(
            [("external-findings-heading", f"External findings ({len(external_findings)})")]
            if external_findings
            else []
        ),
        ("plan-heading", f"Plan ({len(live)})"),
        *(
            [("change-records-heading", f"Change records ({len(change_records)})")]
            if change_records
            else []
        ),
        ("evidence-heading", f"Evidence ({evidence_count})"),
        ("extensions-heading", f"More time ({len(extensions)})"),
        *([("decisions-heading", f"Signed decisions ({len(decisions)})")] if decisions else []),
        ("approvals-heading", f"Approved revisions ({len(approvals)})"),
        ("effectiveness-heading", f"Effectiveness check ({len(checks)})"),
        ("closing-heading", "Closing"),
        ("recurrence-heading", f"Recurrence watch ({len(marks)})"),
        ("history-heading", "History"),
    ]
    return render(
        request,
        "nonconformance/capa_detail.html",
        {
            "page_title": f"{capa.number} {capa.title}",
            "capa": capa,
            "actions": actions,
            "change_records": change_records,
            "live_count": len(live),
            "open_count": len(open_actions),
            "extensions": extensions,
            "evidenced": evidenced,
            "file_scans": _file_scans(file for action in actions for file in action.attached_files),
            "evidence_count": evidence_count,
            "has_evidence_files": any(action.attached_files for action in actions),
            "no_systems": _no_systems(),
            "overdue_label": (
                f"{overdue_count} overdue action{'s' if overdue_count != 1 else ''}"
                if overdue_count and not closed
                else ""
            ),
            "today": today,
            "links": links,
            "references": references,
            "trends": trends,
            "audit_findings": audit_findings,
            "external_findings": external_findings,
            "watches": watches,
            "marks": marks,
            "watch_days": recurrence.watch_days(),
            "links_empty": (
                "Link the nonconformances this CAPA answers. A preventive action may have none."
                if work
                else "Its owner or a supervisor links nonconformances while it is open."
            ),
            "approvals": approvals,
            "decisions": decisions,
            "closings": closings,
            "checks": list(reversed(checks)),
            "failed": failed,
            "failed_on": capa_services.check_day(failed) if failed else None,
            "check_waits": bool(capa.check_from and today < capa.check_from),
            "plan_state": _plan_state(capa, failed),
            "plan_open": plan_open,
            "plan_refusal": plan_refusal if work else "",
            "submit_refusal": submit_refusal,
            "plan_pending": capa.plan_changed or not capa.approved_revision or failed is not None,
            "can_work": work,
            "is_supervisor": supervisor,
            "is_closed": closed,
            "in_check": in_check,
            "can_check": can_check,
            "check_refusal": check_refusal,
            "can_approve": can_approve,
            "approve_refusal": approve_refusal,
            "status_moves": bool(capa_services.status_choices(capa)) and work,
            "close_refusal": close_refusal,
            "next_step": next_step,
            "has_own_actions": any(action.can_finish for action in actions),
            "has_own_evidence": any(action.can_add_evidence for action in actions),
            "history": _history(capa, actions, {trend.pk: trend.number for trend in trends}),
            "toc": toc,
        },
    )


# ------------------------------------------------------------------------------ opening a CAPA


def _page(request, template, context):
    response = render(request, template, context)
    add_never_cache_headers(response)
    return response


@login_required
@_drawn_in_reading
def capa_create(request):
    user = request.user
    capa_selectors.staff_capas(user)  # staff only; 404 while the module is off
    if not is_supervisor(user):  # the service checks again under its locks
        raise PermissionDenied(capa_services.OPENER)
    form = CapaCreateForm(request.POST or None)
    list_url = reverse("nonconformance:capa-list")
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            capa = capa_services.raise_capa(
                actor=user,
                title=data["title"],
                laboratory=data["laboratory"],
                problem=data["problem"],
                origin=data["origin"],
                owner=data.get("owner"),
            )
        except ValidationError as exc:
            _errors(form, exc)
        except PermissionDenied as exc:
            if not _still_staff(user):
                raise
            form.add_error(None, str(exc))
        else:
            messages.success(request, f"CAPA {capa.number} opened.")
            return redirect(_capa_url(capa))
    contents = kept.prepare(request, form, _key("new"))
    return _page(
        request,
        "nonconformance/capa_open.html",
        {
            "page_title": "New CAPA",
            "form": form,
            "kept": contents,
            "submit_label": "Open CAPA",
            "cancel_url": list_url,
            "crumbs": [(LIST_TITLE, list_url), ("New CAPA", None)],
        },
    )


@login_required
@_drawn_in_reading
def capa_from_nonconformance(request, pk):
    """Start a CAPA from a nonconformance (its owner or a supervisor), linked to it."""
    user = request.user
    nc = _record_or_404(user, pk)
    can_choose_owner = is_supervisor(user) or bool(request.POST.get("owner"))
    laboratory = active_laboratory(nc)
    form = OpenFromNonconformanceForm(
        request.POST or None,
        can_choose_owner=can_choose_owner,
        initial={
            **_revision(nc),
            "title": nc.title,
            "laboratory": laboratory.pk if laboratory else None,
        },
    )
    title = "Start a CAPA"

    def apply(data):
        capa = capa_services.open_from_nonconformance(actor=user, nc=nc, **data)
        return _capa_url(capa)  # the new CAPA's page

    return _form_response(
        request,
        nc,
        form,
        title=title,
        submit_label=title,
        apply=apply,
        allowed=capa_services.can_open_from(user, nc),
        refusal=capa_services.FROM_NC,
        success="CAPA opened and linked to this nonconformance.",
        keep=f"nc-{nc.pk}-capa-new",
        notes=(
            NO_PATIENT_DATA,
            f"The CAPA is linked to {nc.number}, which records that a CAPA is needed.",
        ),
        unavailable=nc_services.CLOSED if nc.is_closed else "",
    )


@login_required
@_drawn_in_reading
def capa_decision(request, pk):
    """A nonconformance's CAPA decision: no CAPA needed, with the reason, or linked to an open
    CAPA by its number (its owner or a supervisor, while it is open)."""
    user = request.user
    nc = _record_or_404(user, pk)
    form = CapaDecisionForm(request.POST or None, initial=_revision(nc))

    def apply(data):
        if data["decision"] == CapaDecisionForm.NOT_NEEDED:
            capa_services.record_no_capa(
                actor=user, nc=nc, expected_revision=data["expected_revision"], note=data["note"]
            )
            return
        number = _capa_number(data["number"])
        capa = capa_selectors.staff_capas(user).filter(number=number).first() if number else None
        if capa is None:
            raise _unknown(request, nc, "number", NO_CAPA, nc_services.STALE)
        capa_services.link_from_nonconformance(
            actor=user,
            nc=nc,
            expected_revision=data["expected_revision"],
            capa=capa,
            reason=data["note"],
        )

    return _form_response(
        request,
        nc,
        form,
        title="Record CAPA decision",
        submit_label="Record decision",
        apply=apply,
        allowed=nc_services.can_work(user, nc),
        refusal=nc_services.WORK,
        success="CAPA decision recorded.",
        keep=f"nc-{nc.pk}-capa-decision",
        notes=(
            f"Nonconformance {nc.number}: {nc.title}.",
            "A nonconformance records whether a CAPA is needed before it closes. To open a new "
            "CAPA for it, use Start a CAPA on its page.",
        ),
        unavailable=nc_services.CLOSED if nc.is_closed else "",
    )


# ------------------------------------------------------------------------------ working a CAPA


@login_required
@_drawn_in_reading
def capa_edit(request, pk):
    user = request.user
    capa = _capa_or_404(user, pk)
    form = CapaDetailsForm(
        request.POST or None,
        initial={
            **_revision(capa),
            "title": capa.title,
            "laboratory": capa.laboratory_id,
            "problem": capa.problem,
            "origin": capa.origin,
        },
    )
    return _form(
        request,
        capa,
        form,
        title=f"Edit {capa.number}",
        submit_label="Save changes",
        apply=lambda data: capa_services.update_details(actor=user, capa=capa, **data),
        allowed=capa_services.can_work(user, capa),
        refusal=WORK_REFUSAL,
        success="Details saved.",
        keep=_key(capa.pk, "edit"),
        notes=(NO_PATIENT_DATA,),
        unavailable=_closed(capa),
    )


@login_required
@_drawn_in_reading
def capa_owner(request, pk):
    user = request.user
    capa = _capa_or_404(user, pk)
    form = CapaOwnerForm(request.POST or None, initial={**_revision(capa), "owner": capa.owner_id})
    title = "Change owner" if capa.owner_id else "Choose owner"
    return _form(
        request,
        capa,
        form,
        title=title,
        submit_label=title,
        apply=lambda data: capa_services.set_owner(actor=user, capa=capa, **data),
        allowed=is_supervisor(user),
        refusal="A supervisor chooses the owner.",
        success="Owner saved.",
        keep=_key(capa.pk, "owner"),
        notes=("The owner works the CAPA with the supervisors and cannot close it.",),
        unavailable=_closed(capa),
    )


@login_required
@_drawn_in_reading
def capa_status(request, pk):
    user = request.user
    capa = _capa_or_404(user, pk)
    key = _key(capa.pk, "status")
    taken = _take(request, key)
    moves = capa_services.status_choices(capa)
    if _typed_earlier(taken, capa.revision):
        # Typed against an earlier revision: drawn with it, so its save is refused as changed
        # since; the status chosen then stays offered, whatever the moves are now.
        moves = STATUS_MOVES_TO
    form = CapaStatusForm(request.POST or None, choices=moves, initial=_revision(capa))
    unavailable = _closed(capa) or (
        ""
        if moves
        else "Its status moves with the plan's approval, its effectiveness check and its closing."
    )
    notes = ()
    if capa.status == CapaStatus.EFFECTIVENESS_CHECK:
        notes = (
            "Moving it back to Implementing clears the result of its effectiveness check; the "
            "check stays listed on the CAPA.",
        )
    return _form(
        request,
        capa,
        form,
        title="Change status",
        submit_label="Change status",
        apply=lambda data: capa_services.change_status(actor=user, capa=capa, **data),
        allowed=capa_services.can_work(user, capa),
        refusal=WORK_REFUSAL,
        success="Status changed.",
        keep=key,
        taken=taken,
        notes=notes,
        extra={"current_status": capa.get_status_display()},
        unavailable=unavailable,
    )


@login_required
@_drawn_in_reading
def capa_investigation(request, pk):
    user = request.user
    capa = _capa_or_404(user, pk)
    lists = capa_services.current_settings()
    form = InvestigationForm(
        request.POST or None,
        levels=lists.risk_levels,
        methods=lists.root_cause_methods,
        current_level=capa.risk_level,
        current_method=capa.root_cause_method,
        initial={
            **_revision(capa),
            "extent": capa.extent,
            "risk_level": capa.risk_level,
            "risk_reasoning": capa.risk_reasoning,
            "root_cause": capa.root_cause,
            "root_cause_method": capa.root_cause_method,
        },
    )
    notes = [NO_PATIENT_DATA]
    if not lists.risk_levels or not lists.root_cause_methods:
        notes.append(
            "The laboratory's risk levels or root-cause methods are not listed yet: a supervisor "
            "adds them under CAPA lists."
        )
    return _form(
        request,
        capa,
        form,
        title="Record investigation",
        submit_label="Save investigation",
        apply=lambda data: capa_services.record_investigation(actor=user, capa=capa, **data),
        allowed=capa_services.can_work(user, capa),
        refusal=WORK_REFUSAL,
        success="Investigation saved.",
        keep=_key(capa.pk, "investigation"),
        notes=tuple(notes),
        unavailable=_closed(capa),
    )


@login_required
@_drawn_in_reading
def capa_effectiveness(request, pk):
    user = request.user
    capa = _capa_or_404(user, pk)
    form = EffectivenessForm(request.POST or None, initial=_revision(capa))
    return _form(
        request,
        capa,
        form,
        title="Record effectiveness",
        submit_label="Record effectiveness",
        apply=lambda data: capa_services.record_effectiveness(actor=user, capa=capa, **data),
        allowed=capa_services.can_work(user, capa),
        refusal=WORK_REFUSAL,
        success="Effectiveness check recorded.",
        keep=_key(capa.pk, "effectiveness"),
        notes=(
            "Check what the plan planned, below. Every check is kept on the CAPA. Not effective "
            "returns the CAPA to Implementing: change the plan, plan the next check on a later "
            "day and send the plan for approval.",
        ),
        extra={"planned_check": True},
        unavailable=capa_services.check_refusal(
            capa,
            capa_services.unfinished_count(capa),
            capa_services.unverified_count(capa),
            capa_services.failed_check(capa),
            timezone.localdate(),
        ),
    )


@login_required
@_drawn_in_reading
def capa_check_plan(request, pk):
    """Plan the effectiveness check, or change it: what will be checked and the first day it can
    be done, while the plan can change (the owner or a supervisor)."""
    user = request.user
    capa = _capa_or_404(user, pk)
    approved = bool(capa.approved_revision)
    form = PlanCheckForm(
        request.POST or None,
        initial={
            **_revision(capa),
            "check_plan": capa.check_plan,
            "check_from": capa.check_from,
        },
    )
    notes = [NO_PATIENT_DATA]
    failure = capa_services.latest_failure(capa)
    if failure is not None:
        on = capa_services.check_day(failure).isoformat()
        notes.append(
            f"Check {failure.number} found revision {failure.plan_revision} of the plan not "
            f"effective on {on}: plan the next check on a later day."
        )
        form.fields["check_from"].help_text = (
            "The first day the check can be recorded: leave enough time for the actions to show "
            f"their effect. A day after {on}."
        )
    if approved:
        notes.append(
            "A change to the planned check is a change to the plan: the plan waits for a new "
            "approval before the CAPA moves to Effectiveness check."
        )
    else:
        notes.append("The check is approved and signed with the plan.")
    return _form(
        request,
        capa,
        form,
        title="Plan effectiveness check",
        submit_label="Save planned check",
        apply=lambda data: capa_services.plan_check(actor=user, capa=capa, **data),
        allowed=capa_services.can_work(user, capa),
        refusal=WORK_REFUSAL,
        success="Effectiveness check planned.",
        keep=_key(capa.pk, "check"),
        notes=tuple(notes),
        unavailable=_closed(capa) or capa_services.plan_refusal(capa),
    )


def _closing_reading(user, pk):
    """The CAPA and what closing it would sign, from one reading (inside the page's own on GET)."""
    from accounts.models import User

    with one_reading():
        capa = _capa_or_404(user, pk)
        unfinished = capa_services.unfinished_count(capa)
        unverified = capa_services.unverified_count(capa)
        facts = capa_services.closing_facts(capa)
        signer = User.objects.get(pk=user.pk)
    return Closing(
        record=capa,
        facts=facts,
        signer=signer,
        unavailable=capa_services.close_refusal(user, capa, unfinished, unverified),
        allowed=is_supervisor(user),
        url=_capa_url(capa),
    )


@login_required
@_drawn_in_reading
def capa_close(request, pk):
    """Close the CAPA and sign the closing (a supervisor who is not its owner): the page shows
    exactly what is signed (capa_services.closing_facts) and views._closing_response handles the
    signing."""
    user = request.user
    title = "Close CAPA"

    def close(capa, data, proof, request_ref):
        capa_services.close(
            actor=user,
            capa=capa,
            expected_revision=data["expected_revision"],
            note=data["note"],
            proof=proof,
            shown_digest=data["shown_digest"],
            request_ref=request_ref,
        )

    return _closing_response(
        request,
        lambda: _closing_reading(user, pk),
        form_class=CloseForm,
        close=close,
        stale=capa_services.STALE,
        refusal=capa_services.CLOSER,
        success="CAPA closed and signed.",
        keep=_key(pk, "close"),
        template="nonconformance/capa_close.html",
        context=lambda state: {
            "page_title": title,
            "capa": state.record,
            "submit_label": "Sign and close",
            "file_scans": _file_scans(capa_selectors.evidence_files(state.record)),
            "crumbs": _crumbs(state.record, title),
        },
    )


@login_required
@_drawn_in_reading
def capa_reopen(request, pk):
    user = request.user
    capa = _capa_or_404(user, pk)
    form = ReasonForm(request.POST or None, initial=_revision(capa))
    back = "Implementing" if capa.approved_revision else "Investigating"
    return _form(
        request,
        capa,
        form,
        title="Reopen CAPA",
        submit_label="Reopen CAPA",
        apply=lambda data: capa_services.reopen(actor=user, capa=capa, **data),
        allowed=is_supervisor(user),
        refusal="A supervisor reopens a CAPA.",
        success="CAPA reopened.",
        keep=_key(capa.pk, "reopen"),
        notes=(
            f"It returns to {back}. Its signed closing and its effectiveness checks stay on the "
            "CAPA; the result of the last check is cleared, so it is checked again before it "
            "closes.",
        ),
        unavailable=capa_services.reopen_refusal(user, capa),
    )


# ------------------------------------------------------------------------------ nonconformances


@login_required
@_drawn_in_reading
def capa_link(request, pk):
    user = request.user
    capa = _capa_or_404(user, pk)
    form = LinkNonconformanceForm(request.POST or None, initial=_revision(capa))

    def apply(data):
        number = _nc_number(data["number"])
        nc = selectors.staff_nonconformances(user).filter(number=number).first() if number else None
        if nc is None:
            raise _unknown(request, capa, "number", NO_RECORD, capa_services.STALE)
        capa_services.link_nonconformance(
            actor=user,
            capa=capa,
            expected_revision=data["expected_revision"],
            nc=nc,
            reason=data["reason"],
        )

    return _form(
        request,
        capa,
        form,
        title="Link a nonconformance",
        submit_label="Link nonconformance",
        apply=apply,
        allowed=capa_services.can_work(user, capa),
        refusal=WORK_REFUSAL,
        success="Nonconformance linked.",
        keep=_key(capa.pk, "link"),
        notes=(
            "An open nonconformance linked here records that a CAPA is needed, so linking it "
            "also takes its owner or a supervisor. A closed one is listed, unchanged.",
        ),
        unavailable=_closed(capa),
    )


def _live(actions):
    return [action for action in actions if action.state != CapaActionState.REMOVED]


def _capa_and_link(user, pk, link_pk):
    """(CAPA, link) read together in one statement (staff only; 404 while the module is off)."""
    capas = capa_selectors.staff_capas(user)
    link = (
        CapaLink.objects.filter(pk=link_pk, capa_id=pk, capa__in=capas)
        .select_related("capa", "capa__owner", "nonconformance", "added_by")
        .first()
    )
    if link is None:
        raise Http404("No such linked nonconformance.")
    return link.capa, link


@login_required
@_drawn_in_reading
def capa_unlink(request, pk, link_pk):
    user = request.user
    capa, link = _capa_and_link(user, pk, link_pk)
    form = UnlinkForm(
        request.POST or None,
        initial={**_revision(capa), "nc_revision": link.nonconformance.revision},
    )
    if request.method == "POST":
        # The revision the posted form carried; a form without one keeps nothing any form of this
        # page will take back.
        carried = whole_number(request.POST.get("nc_revision")) or "none"
    else:
        carried = link.nonconformance.revision
    return _form(
        request,
        capa,
        form,
        title="Remove linked nonconformance",
        submit_label="Remove",
        apply=lambda data: capa_services.unlink_nonconformance(
            actor=user,
            capa=capa,
            link=link,
            expected_revision=data["expected_revision"],
            expected_nc_revision=data["nc_revision"],
            reason=data["reason"],
        ),
        allowed=capa_services.can_work(user, capa),
        refusal=WORK_REFUSAL,
        success="Linked nonconformance removed.",
        # Kept under the nonconformance's revision the form carries (posted, on a refused save) as
        # well as the CAPA's (the form's own): a copy typed against an earlier revision of the
        # nonconformance is never given back to this form.
        keep=_key(capa.pk, "link", link.pk, "remove", "nc", carried),
        destructive=True,
        notes=(
            "The link stays in both histories. An open nonconformance left with no CAPA records "
            "its CAPA decision again before it closes.",
        ),
        extra={"link": link},
        unavailable=_closed(capa)
        or ("" if link.removed_at is None else "This nonconformance is no longer linked."),
    )


# ------------------------------------------------------------------------------ the plan


def _plan_unavailable(capa):
    return capa_services.plan_refusal(capa)


@login_required
@_drawn_in_reading
def capa_action_add(request, pk):
    user = request.user
    capa = _capa_or_404(user, pk)
    form = CapaActionForm(request.POST or None, initial=_revision(capa))
    return _form(
        request,
        capa,
        form,
        title="Add action",
        submit_label="Add action",
        apply=lambda data: capa_services.add_action(actor=user, capa=capa, **data),
        allowed=capa_services.can_work(user, capa),
        refusal=WORK_REFUSAL,
        success="Action added. It opens when the plan is approved.",
        keep=_key(capa.pk, "action-add"),
        notes=(
            "The action waits for the plan's approval before it opens."
            + (
                f" Revision {capa.approved_revision} of the plan is approved: adding an action "
                "changes it, and the change needs a new approval."
                if capa.approved_revision
                else ""
            ),
        ),
        unavailable=_plan_unavailable(capa),
    )


def _capa_and_action(user, pk, action_pk):
    """(CAPA, action) read together in one statement (staff only; 404 while the module is off)."""
    capas = capa_selectors.staff_capas(user)
    action = (
        CapaAction.objects.filter(pk=action_pk, capa_id=pk, capa__in=capas)
        .select_related("owner", "finished_by", "returned_by", "capa", "capa__owner")
        .first()
    )
    if action is None:
        raise Http404("No such action.")
    return action.capa, action


def _action_unavailable(capa, action, *states):
    if refusal := _plan_unavailable(capa):
        return refusal
    if action.state not in states:
        return "This action no longer changes."
    return ""


@login_required
@_drawn_in_reading
def capa_action_edit(request, pk, action_pk):
    user = request.user
    capa, action = _capa_and_action(user, pk, action_pk)
    approved = action.approved_in is not None
    form = CapaActionForm(
        request.POST or None,
        initial={
            **_revision(capa),
            "kind": action.kind,
            "description": action.description,
            "owner": action.owner_id,
            "due_on": action.due_on,
            "done_when": action.done_when,
        },
    )
    notes = ["A due date already past may stay as it is; a new one is today or later."]
    if approved:
        notes.append(
            f"Revision {action.approved_in} of the plan approved this action: a change needs a "
            "reason, and the action waits for the plan's next approval before it is worked on "
            "again."
        )
    return _form(
        request,
        capa,
        form,
        title="Change action",
        submit_label="Save changes",
        apply=lambda data: capa_services.update_action(
            actor=user, capa=capa, action=action, **data
        ),
        allowed=capa_services.can_work(user, capa),
        refusal=WORK_REFUSAL,
        success="Action saved.",
        keep=_key(capa.pk, "action", action.pk, "edit"),
        notes=tuple(notes),
        unavailable=_action_unavailable(
            capa, action, CapaActionState.PLANNED, CapaActionState.OPEN
        ),
    )


@login_required
@_drawn_in_reading
def capa_action_remove(request, pk, action_pk):
    user = request.user
    capa, action = _capa_and_action(user, pk, action_pk)
    form = ReasonForm(request.POST or None, initial=_revision(capa))
    notes = ["The action stays listed as removed, with your reason."]
    if action.approved_in is not None:
        notes.append("Removing an approved action changes the plan: the next approval lists it.")
    return _form(
        request,
        capa,
        form,
        title="Remove action",
        submit_label="Remove action",
        apply=lambda data: capa_services.remove_action(
            actor=user, capa=capa, action=action, **data
        ),
        allowed=capa_services.can_work(user, capa),
        refusal=WORK_REFUSAL,
        success="Action removed from the plan.",
        keep=_key(capa.pk, "action", action.pk, "remove"),
        destructive=True,
        notes=tuple(notes),
        extra={"action": action},
        unavailable=_action_unavailable(
            capa, action, CapaActionState.PLANNED, CapaActionState.OPEN
        ),
    )


@login_required
@_drawn_in_reading
def capa_action_done(request, pk, action_pk):
    user = request.user
    capa, action = _capa_and_action(user, pk, action_pk)
    form = FinishCapaActionForm(request.POST or None, initial=_revision(capa))
    unavailable = _closed(capa) or (
        "" if action.state == CapaActionState.OPEN else "Only an open action is marked done."
    )
    return _form(
        request,
        capa,
        form,
        title="Mark done",
        submit_label="Mark done",
        apply=lambda data: capa_services.finish_action(
            actor=user, capa=capa, action=action, **data
        ),
        allowed=capa_services.can_finish_action(user, capa, action),
        refusal=capa_services.FINISHER,
        success="Action marked done. Someone else verifies it.",
        keep=_key(capa.pk, "action", action.pk, "done"),
        notes=(
            "Someone other than its person and you then verifies it: the CAPA's owner or a "
            "supervisor. A request for more time still waiting lapses.",
            "Add files or link records that show it was done from the CAPA's Evidence panel, "
            "before or after marking it done, until it is verified.",
        ),
        extra=lambda: {"action": action, "evidence": _evidence_for(capa, action)},
        unavailable=unavailable,
    )


@login_required
@_drawn_in_reading
def capa_action_verify(request, pk, action_pk):
    user = request.user
    from accounts.models import User

    def read():
        with one_reading():
            capa, action = _capa_and_action(user, pk, action_pk)
            files, records = _evidence_for(capa, action)
            facts = capa_services.verification_facts(capa, action, files, records)
            capa.verifying = action
            capa.evidence = (files, records)
            return Closing(
                record=capa,
                facts=facts,
                signer=User.objects.get(pk=user.pk),
                allowed=capa_services.can_work(user, capa),
                unavailable=capa_services.verify_refusal(user, capa, action),
                url=_capa_url(capa),
                hidden={"shown_evidence": facts["evidence_digest"]},
                changed=capa_services.EVIDENCE_CHANGED,
            )

    def verify(capa, data, proof, request_ref):
        capa_services.verify_action(
            actor=user,
            capa=capa,
            action=capa.verifying,
            result=data["result"],
            note=data["note"],
            expected_revision=data["expected_revision"],
            shown_evidence=data["shown_evidence"],
            shown_digest=data["shown_digest"],
            proof=proof,
            request_ref=request_ref,
        )

    return _closing_response(
        request,
        read,
        form_class=VerifyCapaActionForm,
        close=verify,
        stale=capa_services.STALE,
        refusal=capa_services.VERIFIER,
        success="Verification recorded.",
        keep=_key(pk, "action", action_pk, "verify"),
        template="nonconformance/capa_form.html",
        context=lambda state: {
            "page_title": "Verify action",
            "submit_label": "Record verification",
            "crumbs": _crumbs(state.record, "Verify action"),
            "capa": state.record,
            "verifying": True,
            "action": state.record.verifying,
            "evidence": state.record.evidence,
            "notes": (
                "Check what was done, and its evidence, against what will show it is done. Not "
                "verified returns the action to Open for its person, with your reason and what "
                "was done shown on it until "
                "it is marked done again or removed.",
                *(
                    (
                        "Not verified also moves the CAPA back to Implementing and clears the "
                        "result of its effectiveness check; the check stays listed on the CAPA.",
                    )
                    if state.record.status == CapaStatus.EFFECTIVENESS_CHECK
                    else ()
                ),
            ),
        },
    )


# ------------------------------------------------------------------------------ evidence

NO_PERSON_EVIDENCE = (
    "Every staff role reads CAPAs. Link the records that show the action was done, such as a "
    "report, a lot or a shipment, by their number, or choose Other for another kind of record. "
    "Patients, research participants and donors cannot be linked here. Do not put a person's name "
    "in a label."
)
KEPT_AS_ADDED = (
    "A file is kept as added: it cannot be changed or deleted. A supervisor can withdraw it with "
    "a reason."
)


def _evidence_for(capa, action):
    """(files, records): `action`'s evidence files, withdrawn ones included, and its records
    linked now, oldest first, read with the form that shows them."""
    files = list(capa_selectors.evidence_files(capa).filter(action=action))
    records = list(capa_selectors.evidence_links(capa).filter(action=action))
    return files, records


def _evidence_form(request, capa, action, form, *, keep, **kwargs):
    """A form that adds evidence to `action`: whoever may mark it done, while it is open or waiting
    for verification (capa_services.evidence_refusal). The action and its evidence so far are
    shown above the fields."""
    extra = kwargs.pop("extra", {})
    return _form(
        request,
        capa,
        form,
        allowed=capa_services.can_add_evidence(request.user, capa, action),
        refusal=capa_services.EVIDENCE_ADDER,
        keep=keep,
        extra=lambda: {"action": action, "evidence": _evidence_for(capa, action), **extra},
        **kwargs,
    )


@login_required
@_drawn_in_reading
def capa_evidence_add(request, pk, action_pk):
    user = request.user
    capa, action = _capa_and_action(user, pk, action_pk)
    form = EvidenceFilesForm(request.POST or None, request.FILES or None, initial=_revision(capa))
    return _evidence_form(
        request,
        capa,
        action,
        form,
        title="Add evidence files",
        submit_label="Add files",
        apply=lambda data: capa_services.add_evidence_files(
            actor=user, capa=capa, action=action, **data
        ),
        success="Saved to the action's evidence.",
        keep=_key(capa.pk, "action", action.pk, "evidence-files"),
        notes=(NO_PATIENT_FILES, KEPT_AS_ADDED),
        extra={"multipart": True},
        unavailable=capa_services.evidence_refusal(capa, action),
    )


@login_required
@_drawn_in_reading
def capa_evidence_link(request, pk, action_pk):
    user = request.user
    capa, action = _capa_and_action(user, pk, action_pk)
    form = EvidenceRecordForm(request.POST or None, initial=_revision(capa))
    return _evidence_form(
        request,
        capa,
        action,
        form,
        title="Link a record as evidence",
        submit_label="Link record",
        apply=lambda data: capa_services.link_evidence_record(
            actor=user, capa=capa, action=action, **data
        ),
        success="Record linked to the action's evidence.",
        keep=_key(capa.pk, "action", action.pk, "evidence-record"),
        notes=(NO_PERSON_EVIDENCE,),
        unavailable=capa_services.evidence_refusal(capa, action) or _no_systems(),
    )


def _capa_and_evidence_link(user, pk, link_pk):
    """(CAPA, evidence record) read together in one statement, so the form's revision and the
    record it names come from the same moment (staff only; 404 while the module is off)."""
    capas = capa_selectors.staff_capas(user)
    row = (
        CapaEvidenceLink.objects.filter(pk=link_pk, action__capa_id=pk, action__capa__in=capas)
        .select_related(
            "action",
            "action__owner",
            "action__capa",
            "action__capa__owner",
            "link",
            "link__system",
            "added_by",
        )
        .first()
    )
    if row is None:
        raise Http404("No such linked record.")
    return row.action.capa, row


@login_required
@_drawn_in_reading
def capa_evidence_unlink(request, pk, link_pk):
    user = request.user
    # What a session limit kept of this form (accounts.kept), taken first: a copy typed before the
    # record was removed is drawn like that form's POST.
    key = _key(pk, "evidence-record", link_pk, "remove")
    taken = _take(request, key)
    capa, row = _capa_and_evidence_link(user, pk, link_pk)
    drawn_before = _posted_earlier(request, capa.revision) or _typed_earlier(taken, capa.revision)
    if row.removed_at is not None and not drawn_before:
        raise Http404("No such linked record.")  # only a form drawn before its removal
    form = ReasonForm(request.POST or None, initial=_revision(capa))

    def apply(data):
        if row.removed_at is not None:
            raise ValidationError(capa_services.EVIDENCE_GONE)
        capa_services.unlink_evidence_record(actor=user, capa=capa, evidence_link=row, **data)

    return _form(
        request,
        capa,
        form,
        title="Remove linked record",
        submit_label="Remove record",
        apply=apply,
        allowed=capa_services.can_add_evidence(user, capa, row.action),
        refusal=capa_services.EVIDENCE_ADDER,
        gone=capa_services.EVIDENCE_GONE,
        success="Linked record removed from the action's evidence.",
        destructive=True,
        notes=("The link stays in the history with your reason.",),
        extra={"evidence_link": row, "action": row.action},
        keep=key,
        taken=taken,
        unavailable=capa_services.evidence_refusal(capa, row.action),
    )


def _capa_and_evidence_file(user, pk, file_pk):
    """(CAPA, evidence file) read together in one statement (staff only; 404 while the module is
    off)."""
    capas = capa_selectors.staff_capas(user)
    evidence_file = (
        CapaEvidenceFile.objects.filter(pk=file_pk, action__capa_id=pk, action__capa__in=capas)
        .select_related("action", "action__owner", "action__capa", "action__capa__owner")
        .select_related("added_by")
        .first()
    )
    if evidence_file is None:
        raise Http404("No such file.")
    return evidence_file.action.capa, evidence_file


@login_required
@_drawn_in_reading
def capa_evidence_withdraw(request, pk, file_pk):
    user = request.user
    capa, evidence_file = _capa_and_evidence_file(user, pk, file_pk)
    form = WithdrawEvidenceForm(request.POST or None, initial=_revision(capa))
    return _form(
        request,
        capa,
        form,
        title="Withdraw evidence file",
        submit_label="Withdraw file",
        apply=lambda data: capa_services.withdraw_evidence_file(
            actor=user, capa=capa, evidence_file=evidence_file, **data
        ),
        allowed=is_supervisor(user),
        refusal=capa_services.EVIDENCE_WITHDRAWER,
        success="File withdrawn.",
        destructive=True,
        keep=_key(capa.pk, "evidence-file", evidence_file.pk, "withdraw"),
        extra={"evidence_file": evidence_file, "action": evidence_file.action},
        unavailable=(
            "This file was already withdrawn." if evidence_file.withdrawn_at is not None else ""
        ),
    )


@never_cache
@login_required
@require_GET
def capa_evidence_download(request, pk, file_pk):
    """Download one of a CAPA action's evidence files (attachments.downloads). The account, its
    role and the file, withdrawn or not, are read in one reading, so the decision and the bytes
    sent agree. Each download is recorded (CapaEvidenceDownload), never with the file's name or
    content."""
    try:
        with one_reading():
            account = reading_account(request)
            evidence_file = capa_selectors.readable_evidence_file(account, pk, file_pk)
            data = capa_selectors.evidence_file_bytes(evidence_file)
    except CapaEvidenceFile.DoesNotExist as error:
        raise Http404("No such file.") from error
    # Recorded with the answer (core.access.keep): not written when the answer fails, and the file
    # is not sent when the record cannot be written.
    access.keep(
        request,
        CapaEvidenceDownload(
            account_id=account.pk,
            capa_id=evidence_file.action.capa_id,
            file_id=evidence_file.pk,
            request_ref=getattr(request, "request_id", "") or "",
        ),
    )
    return file_response(
        data,
        content_type=evidence_file.content_type,
        size=evidence_file.size,
        filename=evidence_file.download_name,
    )


DOWNLOADS_REFUSAL = "Who downloaded a CAPA's evidence is for supervisors."


@never_cache
@login_required
@require_GET
def capa_evidence_downloads(request, pk):
    """Who downloaded the CAPA's evidence files (supervisors): each download, newest first, a
    fixed 25 per page. The role, the CAPA and the downloads come from one reading."""
    with one_reading():
        account = reading_account(request)
        capa = _capa_or_404(account, pk)
        if not is_supervisor(account):
            raise PermissionDenied(DOWNLOADS_REFUSAL)
        # Every page of one reading is drawn as of the first: the pager's links carry `upto`, never
        # beyond the newest download now (0: as of before the first).
        newest = capa_selectors.newest_evidence_download(capa)
        upto = whole_number(request.GET.get("upto"))
        upto = newest if upto is None else min(upto, newest)
        query = request.GET.copy()
        query["upto"] = str(upto)
        request.GET = query
        return render(
            request,
            "nonconformance/capa_evidence_downloads.html",
            {
                "page_title": f"Who downloaded the evidence of {capa.number}",
                "capa": capa,
                "page_obj": capa_selectors.evidence_downloads_page(
                    capa, request.GET.get("page"), upto
                ),
                "record_url": _capa_url(capa),
                "crumbs": _crumbs(capa, "Who downloaded its evidence"),
            },
        )


@login_required
@_drawn_in_reading
def capa_action_extend(request, pk, action_pk):
    user = request.user
    capa, action = _capa_and_action(user, pk, action_pk)
    waiting = CapaActionExtension.objects.filter(action=action, state=ExtensionState.ASKED).exists()
    form = AskExtensionForm(request.POST or None, initial=_revision(capa))
    return _form(
        request,
        capa,
        form,
        title="Ask for more time",
        submit_label="Ask for more time",
        apply=lambda data: capa_services.ask_extension(
            actor=user, capa=capa, action=action, **data
        ),
        allowed=capa_services.can_ask_extension(user, capa, action),
        refusal=capa_services.ASKER,
        success="More time asked for. A supervisor decides.",
        keep=_key(capa.pk, "action", action.pk, "extension"),
        notes=(
            "A supervisor other than you grants or refuses it. Granting moves the due date "
            "without a new approval of the plan; the earlier date stays on the record.",
        ),
        extra={"action": action},
        unavailable=capa_services.ask_refusal(capa, action, waiting),
    )


def _capa_and_extension(user, pk, extension_pk):
    """(CAPA, request for more time) read together in one statement (staff only; 404 while the
    module is off)."""
    capas = capa_selectors.staff_capas(user)
    extension = (
        CapaActionExtension.objects.filter(
            pk=extension_pk, action__capa_id=pk, action__capa__in=capas
        )
        .select_related("action", "action__owner", "action__capa", "action__capa__owner")
        .select_related("asked_by", "decided_by")
        .first()
    )
    if extension is None:
        raise Http404("No such request for more time.")
    return extension.action.capa, extension


@login_required
@_drawn_in_reading
def capa_extension_decide(request, pk, extension_pk):
    user = request.user
    capa, extension = _capa_and_extension(user, pk, extension_pk)
    form = DecideExtensionForm(request.POST or None, initial=_revision(capa))
    return _form(
        request,
        capa,
        form,
        title="Decide on more time",
        submit_label="Record decision",
        apply=lambda data: capa_services.decide_extension(
            actor=user, capa=capa, extension=extension, **data
        ),
        allowed=is_supervisor(user),
        refusal=capa_services.DECIDER,
        success="Decision recorded.",
        keep=_key(capa.pk, "extension", extension.pk, "decide"),
        notes=(
            "Granting moves the action's due date to the date asked for, without a new approval "
            "of the plan. Refusing keeps its due date.",
        ),
        extra={"action": extension.action, "extension": extension},
        unavailable=capa_services.decide_refusal(user, capa, extension),
    )


@login_required
@_drawn_in_reading
def capa_submit(request, pk):
    user = request.user
    capa = _capa_or_404(user, pk)
    form = SubmitPlanForm(request.POST or None, initial=_revision(capa))
    return _form(
        request,
        capa,
        form,
        title="Send plan for approval",
        submit_label="Send for approval",
        apply=lambda data: capa_services.submit_plan(actor=user, capa=capa, **data),
        allowed=capa_services.can_work(user, capa),
        refusal=WORK_REFUSAL,
        success="Plan sent for approval.",
        keep=_key(capa.pk, "plan-submit"),
        notes=(
            "A supervisor approves the plan with a signature, or returns it. Until then the plan "
            "does not change.",
        ),
        unavailable=capa_services.submit_refusal(
            capa, capa_services.live_count(capa), capa_services.latest_failure(capa)
        ),
    )


@login_required
@_drawn_in_reading
def capa_return(request, pk):
    user = request.user
    capa = _capa_or_404(user, pk)
    form = ReasonForm(request.POST or None, initial=_revision(capa))
    back = "Implementing" if capa.approved_revision else "Investigating"
    return _form(
        request,
        capa,
        form,
        title="Return plan for changes",
        submit_label="Return plan",
        apply=lambda data: capa_services.return_plan(actor=user, capa=capa, **data),
        allowed=capa_services.can_work(user, capa),
        refusal=WORK_REFUSAL,
        success="Plan returned for changes.",
        keep=_key(capa.pk, "plan-return"),
        notes=(
            "This withdraws the submission without a signed decision. "
            f"The CAPA goes back to {back} and its plan can change again.",
        ),
        unavailable=_closed(capa)
        or (
            ""
            if capa.status == CapaStatus.PLAN_APPROVAL
            else "The plan is not waiting for approval."
        ),
    )


@login_required
@_drawn_in_reading
def capa_approve(request, pk):
    return _plan_decision(request, pk, rejecting=False)


@login_required
@_drawn_in_reading
def capa_reject(request, pk):
    return _plan_decision(request, pk, rejecting=True)


def _plan_decision(request, pk, *, rejecting):
    from accounts.models import User

    user = request.user
    title = "Reject plan" if rejecting else "Approve plan"

    def read():
        with one_reading():
            capa = _capa_or_404(user, pk)
            actions = capa_services.plan_actions(capa)
            capa.signed_actions = actions
            facts = capa_services.signed_facts(capa, actions, capa.approved_revision + 1)
            if rejecting:
                unavailable = (
                    ""
                    if capa.status == CapaStatus.PLAN_APPROVAL
                    else "The plan is not waiting for approval."
                )
            else:
                unavailable = capa_services.approve_refusal(
                    user, capa, len(_live(actions)), capa_services.latest_failure(capa)
                )
            return Closing(
                record=capa,
                facts=facts,
                signer=User.objects.get(pk=user.pk),
                allowed=is_supervisor(user),
                unavailable=unavailable,
                url=_capa_url(capa),
            )

    def decide(capa, data, proof, request_ref):
        service = capa_services.reject_plan if rejecting else capa_services.approve_plan
        service(
            actor=user,
            capa=capa,
            expected_revision=data["expected_revision"],
            proof=proof,
            shown_digest=data["shown_digest"],
            request_ref=request_ref,
            reason=data["note"] if rejecting else data["reason"],
        )

    def success(state):
        if rejecting:
            return "Plan rejected and returned for changes."
        opened = sum(
            action.state == CapaActionState.PLANNED for action in state.record.signed_actions
        )
        done = f"Plan revision {state.facts['plan_revision']} approved."
        if opened:
            done += f" {opened} action{'s' if opened != 1 else ''} waiting for it opened."
        return done

    return _closing_response(
        request,
        read,
        form_class=RejectPlanForm if rejecting else ApprovePlanForm,
        close=decide,
        stale=capa_services.STALE,
        refusal="A supervisor rejects a CAPA's plan." if rejecting else capa_services.APPROVER,
        success=success,
        keep=_key(pk, "plan-reject") if rejecting else "",
        template="nonconformance/capa_approve.html",
        context=lambda state: {
            "page_title": title,
            "capa": state.record,
            "actions": state.record.signed_actions,
            "revision": state.facts["plan_revision"],
            "rejecting": rejecting,
            "submit_label": "Sign rejection" if rejecting else "Sign approval",
            "crumbs": _crumbs(state.record, title),
        },
    )


# ------------------------------------------------------------------------------ the lists


@login_required
@_drawn_in_reading
def capa_settings(request):
    """The laboratory's risk levels and root-cause methods, and the days a closed CAPA is watched
    for a recurrence (supervisors keep them; every staff role reads them here)."""
    user = request.user
    capa_selectors.staff_capas(user)  # staff only; 404 while the module is off
    lists = capa_services.current_settings()
    keeper = is_supervisor(user)
    if request.method == "POST" and not keeper:
        raise PermissionDenied(capa_services.SETTINGS_KEEPER)
    posted = request.POST if request.method == "POST" else None
    if posted is not None and "recurrence_watch_days" not in posted:
        # A form drawn without the field (the release before, during an upgrade) keeps the period
        # it did not show: the period read now, saved only at the revision that form showed (a save
        # since is refused as stale), and drawn again with the form if it is refused.
        posted = posted.copy()
        days = lists.recurrence_watch_days
        posted["recurrence_watch_days"] = "" if days is None else str(days)
    form = SettingsForm(
        posted,
        initial={
            "expected_revision": lists.revision,
            "risk_levels": "\n".join(lists.risk_levels),
            "root_cause_methods": "\n".join(lists.root_cause_methods),
            "recurrence_watch_days": lists.recurrence_watch_days,
        },
    )
    saved = not lists._state.adding
    if saved:
        form.fields["reason"].required = True
    else:
        del form.fields["reason"]
    if request.method == "POST" and not form.is_valid():
        # A field refused here never reaches the service's revision check: say too that the lists
        # changed since the form was drawn, so the next save is not refused for that afterwards.
        if whole_number(posted.get("expected_revision")) != lists.revision:
            form.add_error(None, capa_services.SETTINGS_STALE)
    elif request.method == "POST":
        try:
            capa_services.save_settings(actor=user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except PermissionDenied as exc:
            if not _still_staff(user):
                raise
            form.add_error(None, str(exc))
        else:
            messages.success(request, "CAPA lists saved.")
            return redirect(reverse("nonconformance:capa-settings"))
    contents = kept.prepare(request, form, _key("settings")) if keeper else None
    list_url = reverse("nonconformance:capa-list")
    return _page(
        request,
        "nonconformance/capa_settings.html",
        {
            "page_title": "CAPA lists",
            "form": form,
            "kept": contents,
            "lists": lists,
            "can_keep": keeper,
            "has_settings": saved,
            "submit_label": "Save lists",
            "cancel_url": list_url,
            "crumbs": [(LIST_TITLE, list_url), ("CAPA lists", None)],
        },
    )
