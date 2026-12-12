"""Staff pages of the internal audits module: the audit and finding lists, an audit's page and its
forms, and the laboratory's finding classes.

As on the nonconformance pages (nonconformance.views, whose form helpers these pages use), every
view starts from internal_audits.selectors (staff only; 404 while the module is off) and every
change goes through internal_audits.services, which checks the role, the audit's state and its
revision again under lock. A page and its forms are drawn from one reading
(core.concurrency.one_reading): each form posts the revision of the audit the page showed, and a
refused save shows the service's message with the input kept. What a person types in a form is
kept across a session limit (accounts.kept) under a key naming the form and the audit
("aud-12-finding-3-edit"); a signature's password never is. Messages are fixed text and saving
redirects to the audit's address only.
"""

from functools import partial

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import CharField, Count, Prefetch, Q, Value
from django.db.models.functions import Cast, Concat, LPad
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from attachments.downloads import file_response
from core import access, modules
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lists import list_response
from core.models import SignOff
from desk.forms import person_name
from desk.permissions import is_supervisor
from desk.selectors import staff_requests
from links.models import RecordType
from locations import quality
from nonconformance.forms import NO_PATIENT_FILES
from nonconformance.models import CapaStatus, Status
from nonconformance.views import (
    Closing,
    _closing_response,
    _drawn_in_reading,
    _errors,
    _file_scans,
    _form_response,
    _posted_earlier,
    _rank,
    _still_staff,
)
from teams.models import TeamMembership

from . import selectors, services
from .forms import NO_PATIENT_TEXT as NO_PATIENT_NOTE
from .forms import (
    SHOW_ALL,
    SHOW_CLOSED,
    SHOW_MINE,
    SHOW_MINE_OVERDUE,
    SHOW_OVERDUE,
    AcknowledgeForm,
    AnswerForm,
    AuditCreateForm,
    AuditFilesForm,
    AuditFilter,
    ClassesForm,
    CloseFindingForm,
    ExaminedForm,
    ExaminedRecordForm,
    FindingFilter,
    FindingForm,
    LinkForm,
    ManagerForm,
    OpenCapaForm,
    OpenNonconformanceForm,
    PlanForm,
    PrepareReportForm,
    QuestionForm,
    QuestionsForm,
    ReasonForm,
    ReportSignForm,
    StatementForm,
    WithdrawAuditFileForm,
)
from .models import (
    NOTED_ANSWERS,
    PLAN_STATUSES,
    Answer,
    AuditAuditor,
    AuditFile,
    AuditFileDownload,
    AuditStatus,
    ChecklistQuestion,
    ExaminedKind,
    Finding,
    FindingLink,
    ProgrammeItem,
    finding_code,
)

LIST_TITLE = "Internal audits"
FINDINGS_TITLE = "Audit findings"
CLASSES_TITLE = "Finding classes"
STATUS_ORDER = [
    AuditStatus.PLANNED,
    AuditStatus.IN_PROGRESS,
    AuditStatus.REPORTED,
    AuditStatus.CLOSED,
]
TEMPLATE = "internal_audits/action_form.html"
NC_MODULE = services.NC_MODULE


def _audit_or_404(user, pk):
    """The audit, read once for the page and its form (404 while the module is off)."""
    audit = (
        selectors.staff_audits(user)
        .select_related("team", "manager", "created_by", "started_by", "laboratory")
        .filter(pk=pk)
        .first()
    )
    if audit is None:
        raise Http404("No such audit.")
    return audit


def _audit_url(audit, anchor=""):
    url = reverse("internal_audits:detail", args=[audit.pk])
    return f"{url}#{anchor}" if anchor else url


def _crumbs(audit, title):
    return [
        (LIST_TITLE, reverse("internal_audits:list")),
        (audit.number, _audit_url(audit)),
        (title, None),
    ]


def _key(*parts):
    """The key what a session limit keeps of a form is kept under (accounts.kept): the form and
    the records it belongs to, by id. No record content."""
    return "-".join(["aud", *(str(part) for part in parts)])


def _form(request, audit, form, *, title, extra=None, anchor="", **kwargs):
    """One form of the audit page (nonconformance.views._form_response, with the audit's address,
    stale message, breadcrumbs and template)."""

    def base():
        return {
            "audit": audit,
            "cancel_url": _audit_url(audit, anchor),
            "crumbs": _crumbs(audit, title),
        }

    def drawn():
        values = extra() if callable(extra) else (extra or {})
        return {**base(), **values}

    kwargs.setdefault("template", TEMPLATE)
    # Saving returns to the audit's address itself: the form dialog reloads the page it was opened
    # from only when the address it is sent to differs from it by more than a fragment.
    return _form_response(
        request,
        audit,
        form,
        title=title,
        url=_audit_url(audit),
        stale=services.STALE,
        extra=drawn,
        base=base,
        **kwargs,
    )


def _revision(audit):
    return {"expected_revision": audit.revision}


def _plan_unavailable(audit):
    if audit.status in PLAN_STATUSES:
        return ""
    return services.CLOSED if audit.is_closed else services.PLAN_FROZEN


def _recording_unavailable(audit, user):
    if audit.status != AuditStatus.IN_PROGRESS:
        return services.PLAN_FROZEN if audit.is_reported else services.NOT_IN_PROGRESS
    row = services.auditor_row(user, audit)
    if row is not None and row.stated_at is None:
        return services.NOT_STATED
    return ""


def _may_record(user, audit):
    return services.auditor_row(user, audit) is not None and services.can_conduct(user)


# ------------------------------------------------------------------------------ lists

AUDIT_COLUMNS = {
    "number": "pk",
    "title": "title",
    "status": "status_rank",
    "team": "team__name",
    "laboratory": "laboratory__name",
    "planned_from": "planned_from",
    "findings": "open_finding_count",
}


def _audit_refine(user):
    def refine(queryset, cleaned):
        queryset = quality.filter_laboratory(queryset, cleaned.get("laboratory"))
        show = cleaned.get("show") or ""
        if show == SHOW_MINE:
            return selectors.mine(selectors.active(queryset), user)
        if show == SHOW_CLOSED:
            return queryset.filter(status=AuditStatus.CLOSED)
        if show == SHOW_ALL:
            return queryset
        return selectors.active(queryset)

    return refine


def audit_list_query(user, today):
    leads = AuditAuditor.objects.filter(is_lead=True, removed_at__isnull=True).select_related(
        "user"
    )
    audits = (
        selectors.with_finding_counts(selectors.staff_audits(user), today)
        .select_related("team", "manager", "laboratory")
        .prefetch_related(Prefetch("auditors", queryset=leads, to_attr="lead_rows"))
        .annotate(status_rank=_rank("status", STATUS_ORDER))
    )
    return {
        "queryset": audits,
        "form_class": AuditFilter,
        "search_fields": ("number", "title", "areas"),
        "filter_fields": {"status": "status"},
        "refine": _audit_refine(user),
    }


@login_required
def audit_list(request):
    user = request.user
    today = services.laboratory_today()
    return list_response(
        request,
        **audit_list_query(user, today),
        columns=AUDIT_COLUMNS,
        default_sort="-planned_from",
        template="internal_audits/audit_list.html",
        title=LIST_TITLE,
        inline=("show", "status", "laboratory"),
        placeholder="Number, title or area",
        extra={
            "can_plan": services.can_conduct(user),
            "has_any": selectors.staff_audits(user).exists(),
            "today": today,
        },
    )


FINDING_COLUMNS = {
    "code": "code_order",
    "laboratory": "audit__laboratory__name",
    "statement": "statement",
    "finding_class": "finding_class",
    "respond_by": "respond_by",
    "recorded_at": "recorded_at",
}


def _finding_refine(user, today):
    def refine(queryset, cleaned):
        queryset = quality.filter_laboratory(
            queryset, cleaned.get("laboratory"), field="audit__laboratory"
        )
        show = cleaned.get("show") or ""
        if show == SHOW_OVERDUE:
            return selectors.overdue_findings(queryset, today)
        if show in (SHOW_MINE, SHOW_MINE_OVERDUE):
            mine = selectors.mine(selectors.staff_audits(user), user)
            if show == SHOW_MINE_OVERDUE:
                return selectors.overdue_findings(queryset, today).filter(audit__in=mine)
            return selectors.open_findings(queryset).filter(audit__in=mine)
        if show == SHOW_ALL:
            return queryset
        return selectors.open_findings(queryset)

    return refine


def finding_list_query(user, today):
    """The findings list's query for `user` on the laboratory day `today`, as its page passes it
    to list_response and a dashboard row to core.lists.list_rows."""
    findings = (
        selectors.staff_findings(user)
        .select_related("audit__laboratory")
        .annotate(
            # By audit, then by finding number within it (AUD-000123-F2 before AUD-000123-F10):
            # both numbers written with the same width, so text order is number order.
            code_order=Concat(
                LPad(Cast("audit_id", CharField()), 20, Value("0")),
                LPad(Cast("number", CharField()), 20, Value("0")),
            ),
            link_count=Count("links", filter=Q(links__removed_at__isnull=True), distinct=True),
        )
    )
    return {
        "queryset": findings,
        "form_class": FindingFilter,
        "search_fields": ("audit__number", "audit__title", "statement", "finding_class"),
        "filter_fields": {},
        "refine": _finding_refine(user, today),
    }


@login_required
def finding_list(request):
    user = request.user
    today = services.laboratory_today()
    return list_response(
        request,
        **finding_list_query(user, today),
        columns=FINDING_COLUMNS,
        default_sort="respond_by",
        template="internal_audits/finding_list.html",
        title=FINDINGS_TITLE,
        inline=("show", "laboratory"),
        placeholder="Audit number, title, finding or class",
        extra={"has_any": selectors.staff_findings(user).exists(), "today": today},
    )


# ------------------------------------------------------------------------------ the audit page

ACTION_TITLES = {
    "internal_audit.created": "Audit planned",
    "internal_audit.plan_updated": "Plan changed",
    "internal_audit.manager_changed": "Another manager named",
    "internal_audit.auditor_stated": "Statement of independence made",
    "internal_audit.started": "Audit started",
    "internal_audit.questions_added": "Questions added",
    "internal_audit.question_updated": "Question changed",
    "internal_audit.question_removed": "Question removed",
    "internal_audit.question_answered": "Question answered",
    "internal_audit.finding_recorded": "Finding recorded",
    "internal_audit.finding_updated": "Finding changed",
    "internal_audit.finding_withdrawn": "Finding withdrawn",
    services.PREPARED: "Report prepared",
    "internal_audit.report_signed": "Report signed",
    "internal_audit.acknowledged": "Report acknowledged",
    "internal_audit.finding_linked": "Record linked to a finding",
    "internal_audit.finding_opened": "Record opened for a finding",
    "internal_audit.finding_unlinked": "Record removed from a finding",
    "internal_audit.finding_closed": "Finding closed",
    "internal_audit.closed": "Audit closed",
    "internal_audit.examined_added": "Added to what was examined",
    "internal_audit.examined_removed": "Removed from what was examined",
    "internal_audit.file_added": "File added",
    "internal_audit.file_withdrawn": "File withdrawn",
}
EXAMINED_EVENTS = ("internal_audit.examined_added", "internal_audit.examined_removed")
FILE_EVENTS = ("internal_audit.file_added", "internal_audit.file_withdrawn")
KIND_LABELS = dict(ExaminedKind.choices)
RECORD_TYPE_LABELS = dict(RecordType.choices)
STATUS_LABELS = dict(AuditStatus.choices)
ANSWER_LABELS = dict(Answer.choices)


def _history(audit, findings, user):
    """The audit's events, oldest first, as history items: coded values (statuses, answers,
    finding codes, question numbers, record numbers, programme items and people) only, never the
    stored text. An
    event about a ticket examined is left out for a reader who may not open that ticket now; a
    file is named as the Files panel names it (a file never changes after it is added)."""
    events = list(services._events(audit).select_related("actor").order_by("occurred_at", "pk"))
    tickets = {
        (event.after or event.before or {}).get("request_id")
        for event in events
        if event.action in EXAMINED_EVENTS
    }
    ticket_numbers = dict(
        staff_requests(user)
        .filter(pk__in=[pk for pk in tickets if type(pk) is int])
        .values_list("pk", "number")
    )
    events = [
        event
        for event in events
        if event.action not in EXAMINED_EVENTS
        or (event.after or event.before or {}).get("kind") != ExaminedKind.TICKET
        or (event.after or event.before or {}).get("request_id") in ticket_numbers
    ]
    file_names = dict(AuditFile.objects.filter(audit=audit).values_list("pk", "original_name"))
    numbers = {finding.pk: finding_code(audit.number, finding.number) for finding in findings}
    question_numbers = dict(
        ChecklistQuestion.objects.filter(audit=audit).values_list("pk", "number")
    )
    from accounts.models import User

    person_ids = set()
    for event in events:
        for data in (event.before or {}, event.after or {}):
            for key in ("manager_id", "lead_id", "user_id"):
                if type(data.get(key)) is int:
                    person_ids.add(data[key])
    people = {user.pk: person_name(user) for user in User.objects.filter(pk__in=person_ids)}
    item_ids = set()
    for event in events:
        for data in (event.before or {}, event.after or {}):
            ids = data.get("programme_item_ids")
            if isinstance(ids, list):
                item_ids.update(pk for pk in ids if type(pk) is int)
    item_codes = {
        item.pk: f"{item.programme.number} item {item.number}"
        for item in ProgrammeItem.objects.filter(pk__in=item_ids).select_related("programme")
    }

    def item_list(ids):
        codes = [item_codes[pk] for pk in ids if type(pk) is int and pk in item_codes]
        return ", ".join(codes) or "None"

    items = []
    for event in events:
        before, after = event.before or {}, event.after or {}
        values = after or before
        changes, detail = [], ""
        if "status" in after and before.get("status") != after["status"]:
            changes.append(
                (
                    "Status",
                    STATUS_LABELS.get(before.get("status"), "—"),
                    STATUS_LABELS.get(after["status"], after["status"]),
                )
            )
        for key, label in (("manager_id", "Manager"), ("lead_id", "Lead auditor")):
            if key in after and key in before and before[key] != after[key]:
                changes.append(
                    (label, people.get(before[key], "Nobody"), people.get(after[key], "Nobody"))
                )
        old_items, new_items = before.get("programme_item_ids"), after.get("programme_item_ids")
        if isinstance(new_items, list) and isinstance(old_items, list) and old_items != new_items:
            changes.append(("Programme items", item_list(old_items), item_list(new_items)))
        if event.action == "internal_audit.auditor_stated":
            detail = people.get(values.get("user_id"), "")
            if values.get("in_team") is True:
                detail = f"{detail}, a member of the team responsible"
        elif event.action == "internal_audit.questions_added":
            added = [item.get("number") for item in values.get("questions", [])]
            detail = ", ".join(str(number) for number in added if type(number) is int)
            detail = f"Questions {detail}" if detail else ""
        elif event.action in (
            "internal_audit.question_updated",
            "internal_audit.question_removed",
        ):
            if type(values.get("number")) is int:
                detail = f"Question {values['number']}"
        elif event.action == "internal_audit.question_answered":
            number = question_numbers.get(values.get("question_id"))
            answer = ANSWER_LABELS.get(after.get("answer"), "")
            if number:
                detail = f"Question {number}: {answer}" if answer else f"Question {number}"
        elif event.action in EXAMINED_EVENTS:
            kind = values.get("kind")
            label = KIND_LABELS.get(kind, "")
            code = (
                ticket_numbers.get(values.get("request_id"))
                if kind == ExaminedKind.TICKET
                else values.get("number")
            )
            if kind == ExaminedKind.RECORD:
                code = RECORD_TYPE_LABELS.get(values.get("record_type"), "")
            detail = f"{label} {code}" if isinstance(code, str) and code else label
        elif event.action in FILE_EVENTS:
            detail = file_names.get(values.get("file_id"), "")
        elif event.action.startswith("internal_audit.finding_"):
            detail = numbers.get(values.get("finding_id"), "")
            record = values.get("number")
            if event.action in (
                "internal_audit.finding_linked",
                "internal_audit.finding_opened",
                "internal_audit.finding_unlinked",
            ) and isinstance(record, str):
                detail = f"{detail}: {record}" if detail else record
        items.append(
            {
                "title": ACTION_TITLES.get(event.action, event.action),
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "changes": changes,
                "detail": detail,
            }
        )
    return items


def _sign_off(audit, acknowledgement=False):
    pk = audit.acknowledgement_sign_off_id if acknowledgement else audit.report_sign_off_id
    if pk is None:
        return None
    sign_off = SignOff.objects.filter(pk=pk).first()
    if sign_off is not None:
        sign_off.is_intact = services.signature_matches(
            audit, sign_off, acknowledgement=acknowledgement
        )
    return sign_off


@login_required
@_drawn_in_reading
def audit_detail(request, pk):
    user = request.user
    audit = _audit_or_404(user, pk)
    today = services.laboratory_today()
    auditors = list(
        AuditAuditor.objects.filter(audit=audit)
        .select_related("user", "removed_by")
        .order_by("removed_at", "-is_lead", "added_at", "pk")
    )
    live = [row for row in auditors if row.removed_at is None]
    members = set(
        TeamMembership.objects.filter(
            team_id=audit.team_id, user_id__in=[row.user_id for row in live]
        ).values_list("user_id", flat=True)
    )
    for row in live:
        row.in_team_now = row.user_id in members
    my_row = next((row for row in live if row.user_id == user.pk), None)
    lead = next((row for row in live if row.is_lead), None)
    questions = list(
        services.live_questions(audit).select_related("answered_by").order_by("number")
    )
    links = FindingLink.objects.select_related(
        "nonconformance", "capa", "added_by", "removed_by"
    ).order_by("added_at", "pk")
    findings = list(
        Finding.objects.filter(audit=audit)
        .select_related("question", "recorded_by", "withdrawn_by", "closed_by")
        .prefetch_related(Prefetch("links", queryset=links, to_attr="all_links"))
        .order_by("number")
    )
    can_conduct = services.can_conduct(user)
    supervisor = is_supervisor(user)
    nc_on = modules.enabled_for(request, NC_MODULE)
    can_follow_up = services.can_follow_up(user, audit) and not audit.is_closed
    can_close = services.can_close_findings(user, audit) and not audit.is_closed
    recording = (
        audit.status == AuditStatus.IN_PROGRESS
        and my_row is not None
        and my_row.stated_at is not None
        and can_conduct
    )
    for finding in findings:
        finding.code = finding_code(audit.number, finding.number)
        finding.live_links = [link for link in finding.all_links if link.removed_at is None]
        finding.removed_links = [link for link in finding.all_links if link.removed_at]
        finding.overdue = (
            finding.is_live and finding.respond_by is not None and finding.respond_by < today
        )
        finding.follow_up_refusal = services.follow_up_refusal(audit, finding)
        finding.unlink_refusal = services.follow_up_refusal(audit, finding, removing=True)
        finding.close_refusal = services.finding_close_refusal(
            audit, finding, linked=bool(finding.live_links)
        )
        for link in finding.live_links:
            record = link.nonconformance or link.capa
            link.record = record
            link.is_capa = link.capa_id is not None
            link.closed = record.status in (Status.CLOSED, CapaStatus.CLOSED)
    live_findings = [finding for finding in findings if finding.withdrawn_at is None]
    examined = list(selectors.examined_rows(user, audit))
    for row in examined:
        row.code = services.examined_code(row)
    files = list(selectors.audit_files(audit))
    programme_items = list(selectors.audit_items(audit))
    docs_on = modules.enabled_for(request, services.DOCUMENTS_MODULE)
    unstated = sum(1 for row in live if row.stated_at is None)
    unanswered = sum(1 for question in questions if not question.answer)
    sign_refusal = services.report_refusal(audit, unstated=unstated, unanswered=unanswered)
    can_prepare = audit.status == AuditStatus.IN_PROGRESS and (
        lead is not None and lead.user_id == user.pk and can_conduct
    )
    prepared = not sign_refusal and services.prepared(audit)
    can_sign = prepared and services.report_signer(user, audit)
    approval_refusal = services.approval_refusal(user, audit) if can_sign else ""
    can_acknowledge = (
        audit.status == AuditStatus.REPORTED
        and audit.acknowledged_at is None
        and audit.manager_id == user.pk
    )
    acknowledgement_refusal = services.acknowledge_refusal(user, audit) if can_acknowledge else ""
    plan_open = audit.status in PLAN_STATUSES and can_conduct
    next_step = ""
    if audit.status == AuditStatus.PLANNED and lead and lead.user_id == user.pk and can_conduct:
        next_step = "start"
    elif my_row is not None and my_row.stated_at is None and audit.status in PLAN_STATUSES:
        next_step = "state"
    elif can_sign and not approval_refusal:
        next_step = "sign"
    elif can_prepare and not prepared:
        next_step = "prepare"
    elif can_acknowledge:
        next_step = "acknowledge"
    toc = [
        ("details-heading", "Details"),
        ("auditors-heading", "Auditors"),
        ("checklist-heading", "Checklist"),
        ("examined-heading", "Examined"),
        ("files-heading", "Files"),
        ("findings-heading", "Findings"),
        ("report-heading", "Report"),
        ("history-heading", "History"),
    ]
    response = render(
        request,
        "internal_audits/audit_detail.html",
        {
            "audit": audit,
            "auditors": auditors,
            "live_auditors": live,
            "lead": lead,
            "my_row": my_row,
            "questions": questions,
            "unanswered": unanswered,
            "findings": findings,
            "live_findings": live_findings,
            "open_count": sum(1 for finding in live_findings if finding.closed_at is None),
            "can_conduct": can_conduct,
            "is_supervisor": supervisor,
            "plan_open": plan_open,
            "recording": recording,
            "recording_refusal": (
                _recording_unavailable(audit, user) if my_row is not None else ""
            ),
            "prepared": prepared,
            "can_prepare": can_prepare,
            "approval_refusal": approval_refusal,
            "sign_refusal": sign_refusal,
            "can_acknowledge": can_acknowledge,
            "acknowledgement_refusal": acknowledgement_refusal,
            "can_change_manager": (
                audit.status == AuditStatus.REPORTED
                and audit.acknowledged_at is None
                and can_conduct
            ),
            "can_follow_up": can_follow_up,
            "can_close": can_close,
            "nc_on": nc_on,
            "can_open_capa": supervisor and nc_on,
            "report_sign_off": _sign_off(audit),
            "acknowledgement": _sign_off(audit, acknowledgement=True),
            "next_step": next_step,
            "noted_answers": sorted(NOTED_ANSWERS),
            "today": today,
            "history": _history(audit, findings, user),
            "programme_items": programme_items,
            "examined": examined,
            "live_examined": [row for row in examined if row.removed_at is None],
            "files": files,
            "docs_on": docs_on,
            "examined_empty": (
                "Nothing was listed as examined before the report was signed."
                if audit.is_reported
                else "The auditors list the tickets, quality records, documents and records in "
                "other systems they examine while the audit is in progress, each with a note."
            ),
            "toc": toc,
        },
    )
    return response


# ------------------------------------------------------------------------------ planning


def _plan_initial(audit):
    rows = list(services.live_auditors(audit))
    return {
        "title": audit.title,
        "areas": audit.areas,
        "laboratory": audit.laboratory_id,
        "processes": audit.processes,
        "requirements": audit.requirements,
        "criteria": audit.criteria,
        "planned_from": audit.planned_from,
        "planned_to": audit.planned_to,
        "team": audit.team_id,
        "manager": audit.manager_id,
        "lead": next((row.user_id for row in rows if row.is_lead), None),
        "auditors": [row.user_id for row in rows if not row.is_lead],
        "items": sorted(services.live_coverage(audit).values_list("item_id", flat=True)),
        "items_offered": True,
    }


def _plan_data(request, current):
    """The plan as posted (None for a page opened with GET). A form without the Programme items
    field's marker (the release before, still served while this one is deployed) said nothing
    about them: it is read as naming the items the plan names now (none for a new audit), so
    saving it leaves them as they are, and a form drawn again after a refusal shows them ticked
    with the marker set, so a choice made there is saved."""
    if request.method != "POST":
        return None
    if "items_offered" in request.POST:
        return request.POST
    data = request.POST.copy()
    data.setlist("items", [str(pk) for pk in current])
    data["items_offered"] = "True"
    return data


def _item_initial(request, items):
    """What "Plan an audit" from a programme item fills in (?item=<id>): the item chosen and its
    area, processes and requirements, when the plan may name it; otherwise only that the form
    offers the programme items."""
    pk = whole_number(request.GET.get("item")) if request.method in ("GET", "HEAD") else None
    item = items.filter(pk=pk).first() if pk else None
    if item is None:
        return {"items_offered": True}
    return {
        "items_offered": True,
        "items": [item.pk],
        "laboratory": quality.active_laboratory(item),
        "areas": item.area,
        "processes": item.processes,
        "requirements": item.requirements,
    }


@login_required
@_drawn_in_reading
def audit_create(request):
    user = request.user
    selectors.staff_audits(user)  # 404 while the module is off; 403 for a non-staff reader
    if not services.can_conduct(user):
        raise PermissionDenied(services.PLANNER)
    eligible = selectors.eligible_auditors()
    items = selectors.plannable_items(services.laboratory_today())
    form = AuditCreateForm(
        _plan_data(request, current=()),
        eligible=eligible,
        items=items,
        initial=_item_initial(request, items),
    )
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            audit = services.create_audit(
                actor=user,
                title=data["title"],
                laboratory=data["laboratory"]
                if "laboratory" in request.POST
                else quality.UNCHANGED,
                areas=data["areas"],
                processes=data["processes"],
                requirements=data["requirements"],
                criteria=data["criteria"],
                planned_from=data["planned_from"],
                planned_to=data["planned_to"],
                team=data["team"],
                manager=data["manager"],
                lead=data["lead"],
                auditors=list(data["auditors"]),
                items=list(data["items"]) if data.get("items_offered") else [],
            )
        except ValidationError as exc:
            _errors(form, exc)
        except PermissionDenied:
            if not _still_staff(user):
                raise
            form.add_error(None, services.PLANNER)
        else:
            messages.success(request, "Audit planned.")
            return redirect(_audit_url(audit))
    response = render(
        request,
        "internal_audits/audit_form.html",
        {
            "form": form,
            "page_title": "Plan an audit",
            "submit_label": "Plan audit",
            "cancel_url": reverse("internal_audits:list"),
            "crumbs": [(LIST_TITLE, reverse("internal_audits:list")), ("Plan an audit", None)],
            "no_auditors": not eligible.exists(),
            "has_items": items.exists(),
        },
    )
    add_never_cache_headers(response)
    return response


@login_required
@_drawn_in_reading
def audit_plan(request, pk):
    user = request.user
    audit = _audit_or_404(user, pk)
    eligible = selectors.eligible_auditors()
    started = audit.status == AuditStatus.IN_PROGRESS
    initial = {**_revision(audit), **_plan_initial(audit)}
    items = selectors.plannable_items(services.laboratory_today(), current=initial["items"])
    form = PlanForm(
        _plan_data(request, current=initial["items"]),
        eligible=eligible,
        items=items,
        initial=initial,
    )

    def apply(data):
        services.update_plan(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            title=data["title"],
            areas=data["areas"],
            laboratory=data["laboratory"] if "laboratory" in request.POST else quality.UNCHANGED,
            processes=data["processes"],
            requirements=data["requirements"],
            criteria=data["criteria"],
            planned_from=data["planned_from"],
            planned_to=data["planned_to"],
            team=data["team"],
            manager=data["manager"],
            lead=data["lead"],
            auditors=list(data["auditors"]),
            items=list(data["items"]) if data.get("items_offered") else None,
            reason=data["reason"],
        )

    notes = []
    if started:
        notes.append("The audit has started: give the reason for the change.")
    notes.append(
        "Choosing another team responsible asks every auditor who has made their statement to "
        "make it again."
    )
    return _form(
        request,
        audit,
        form,
        title="Edit plan",
        submit_label="Save plan",
        apply=apply,
        success="Plan saved.",
        notes=notes,
        template="internal_audits/audit_form.html",
        extra=lambda: {"has_items": items.exists()},
        unavailable=_plan_unavailable(audit),
        allowed=services.can_conduct(user),
        refusal=services.PLANNER,
        keep=_key(audit.pk, "plan"),
    )


@login_required
@_drawn_in_reading
def audit_manager(request, pk):
    user = request.user
    audit = _audit_or_404(user, pk)
    form = ManagerForm(request.POST or None, initial=_revision(audit))
    unavailable = ""
    if audit.status != AuditStatus.REPORTED or audit.acknowledged_at is not None:
        unavailable = services.MANAGER_UNAVAILABLE

    def apply(data):
        services.change_manager(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            manager=data["manager"],
            reason=data["reason"],
        )

    return _form(
        request,
        audit,
        form,
        title="Name another manager",
        submit_label="Name manager",
        apply=apply,
        success="Manager named.",
        notes=[f"Now: {person_name(audit.manager)}. The new manager acknowledges the report."],
        unavailable=unavailable,
        allowed=services.can_conduct(user),
        refusal=services.PLANNER,
        keep=_key(audit.pk, "manager"),
    )


@login_required
@_drawn_in_reading
def audit_statement(request, pk):
    user = request.user
    audit = _audit_or_404(user, pk)
    row = services.auditor_row(user, audit)
    in_team = TeamMembership.objects.filter(team_id=audit.team_id, user_id=user.pk).exists()
    form = StatementForm(request.POST or None, in_team=in_team, initial=_revision(audit))
    unavailable = _plan_unavailable(audit)
    if not unavailable and row is not None and row.stated_at is not None:
        unavailable = "You have made your statement on this audit already."

    def apply(data):
        services.state_independence(
            actor=user,
            shown_in_team=data["shown_in_team"],
            audit=audit,
            expected_revision=data["expected_revision"],
            reason=data["reason"],
        )

    notes = [
        f"I do not audit my own work in this audit: {audit.title}.",
    ]
    if in_team:
        notes.append(
            f"You belong to {audit.team.name}, the team responsible for what is audited. Say "
            "why you audit it all the same."
        )
    return _form(
        request,
        audit,
        form,
        title="Statement of independence",
        submit_label="Make statement",
        apply=apply,
        success="Statement made.",
        notes=notes,
        anchor="auditors-heading",
        unavailable=unavailable,
        allowed=row is not None and services.can_conduct(user),
        refusal="Only an auditor named on this audit makes this statement.",
        keep=_key(audit.pk, "statement"),
    )


@login_required
@_drawn_in_reading
def audit_start(request, pk):
    user = request.user
    audit = _audit_or_404(user, pk)
    form = ReasonForm(request.POST or None, initial=_revision(audit))
    unavailable = "" if audit.status == AuditStatus.PLANNED else "This audit has started already."

    def apply(data):
        services.start(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            reason=data["reason"],
        )

    return _form(
        request,
        audit,
        form,
        title="Start audit",
        submit_label="Start audit",
        apply=apply,
        success="Audit started.",
        notes=[
            "The auditors who have made their statement answer the checklist and record "
            "findings while it is in progress."
        ],
        unavailable=unavailable,
        allowed=services.is_lead(user, audit) and services.can_conduct(user),
        refusal=services.STARTER,
    )


# ------------------------------------------------------------------------------ the checklist


QUESTION_REMOVED = "This question was removed."
LINK_GONE = "This record is no longer linked to this finding."


def _name_removed(request, form, removed_at, message):
    """A form posted after what it concerns was removed names that, whatever else it lacks: the
    message is added to the form before it is checked, so a draft missing a field says it too,
    and the typing is kept (the save is refused before the service)."""
    if request.method == "POST" and removed_at is not None:
        form.add_error(None, message)


def _explain_class(request, form, finding=None):
    """A finding form posted with a class the list has moved or dropped since it was drawn says
    so on the Class field, whatever else the form lacks or whatever else changed: the message is
    added before the form is checked, so nothing is saved and the rest of the typing is kept (the
    service refuses such a class with the same message)."""
    if request.method != "POST":
        return
    name, rule = services.parse_choice(request.POST.get("finding_class", ""))
    if rule is None:
        return
    if finding is not None and (name, rule) == (finding.finding_class, finding.needs_action):
        return
    listed = dict(services.classes_of(services.current_settings()))
    if listed.get(name) == rule:
        return
    message = (
        services.CLASS_MOVED[listed[name]]
        if name in listed
        else "Choose a class from the laboratory's list."
    )
    form.add_error("finding_class", message)


def _audit_and_question(user, pk, question_pk):
    """The audit and one of its questions, a removed one included: a form opened before the
    question was removed is drawn again, when posted, with that message and the typing kept (a
    page opened now returns to the audit with it)."""
    audit = _audit_or_404(user, pk)
    question = (
        ChecklistQuestion.objects.select_related("answered_by")
        .filter(pk=question_pk, audit=audit)
        .first()
    )
    if question is None:
        raise Http404("No such question.")
    return audit, question


@login_required
@_drawn_in_reading
def questions_add(request, pk):
    user = request.user
    audit = _audit_or_404(user, pk)
    form = QuestionsForm(request.POST or None, initial=_revision(audit))

    def apply(data):
        services.add_questions(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            questions=data["questions"],
            reference=data["reference"],
            reason=data["reason"],
        )

    return _form(
        request,
        audit,
        form,
        title="Add questions",
        submit_label="Add questions",
        apply=apply,
        success="Questions added.",
        anchor="checklist-heading",
        unavailable=_plan_unavailable(audit),
        allowed=services.can_conduct(user),
        refusal=services.PLANNER,
        keep=_key(audit.pk, "questions"),
    )


@login_required
@_drawn_in_reading
def question_edit(request, pk, question_pk):
    user = request.user
    audit, question = _audit_and_question(user, pk, question_pk)
    form = QuestionForm(
        request.POST or None,
        initial={**_revision(audit), "text": question.text, "reference": question.reference},
    )
    unavailable = (
        QUESTION_REMOVED
        if question.removed_at
        else _plan_unavailable(audit) or (services.QUESTION_ANSWERED if question.answer else "")
    )

    def apply(data):
        if question.removed_at:  # removed since the form was drawn: say so, keep the typing
            raise ValidationError(QUESTION_REMOVED)
        services.update_question(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            question=question,
            text=data["text"],
            reference=data["reference"],
            reason=data["reason"],
        )

    _name_removed(request, form, question.removed_at, QUESTION_REMOVED)
    return _form(
        request,
        audit,
        form,
        title=f"Edit question {question.number}",
        submit_label="Save question",
        apply=apply,
        success="Question saved.",
        anchor="checklist-heading",
        unavailable=unavailable,
        allowed=services.can_conduct(user),
        refusal=services.PLANNER,
        gone=QUESTION_REMOVED,
        keep=_key(audit.pk, "question", question.pk, "edit"),
    )


@login_required
@_drawn_in_reading
def question_remove(request, pk, question_pk):
    user = request.user
    audit, question = _audit_and_question(user, pk, question_pk)
    form = ReasonForm(request.POST or None, initial=_revision(audit))
    unavailable = (
        QUESTION_REMOVED
        if question.removed_at
        else _plan_unavailable(audit) or (services.QUESTION_ANSWERED if question.answer else "")
    )
    if not unavailable and services.live_findings(audit).filter(question=question).exists():
        unavailable = services.QUESTION_CITED

    def apply(data):
        if question.removed_at:  # removed since the form was drawn: say so, keep the typing
            raise ValidationError(QUESTION_REMOVED)
        services.remove_question(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            question=question,
            reason=data["reason"],
        )

    _name_removed(request, form, question.removed_at, QUESTION_REMOVED)
    return _form(
        request,
        audit,
        form,
        title=f"Remove question {question.number}",
        submit_label="Remove question",
        destructive=True,
        apply=apply,
        success="Question removed.",
        notes=[question.text, "It is kept in the audit's history as removed."],
        anchor="checklist-heading",
        unavailable=unavailable,
        allowed=services.can_conduct(user),
        refusal=services.PLANNER,
        gone=QUESTION_REMOVED,
    )


@login_required
@_drawn_in_reading
def question_answer(request, pk, question_pk):
    user = request.user
    audit, question = _audit_and_question(user, pk, question_pk)
    form = AnswerForm(
        request.POST or None,
        initial={**_revision(audit), "answer": question.answer or None, "note": question.note},
    )

    def apply(data):
        if question.removed_at:  # removed since the form was drawn: say so, keep the typing
            raise ValidationError(QUESTION_REMOVED)
        services.answer_question(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            question=question,
            answer=data["answer"],
            note=data["note"],
            reason=data["reason"],
        )

    _name_removed(request, form, question.removed_at, QUESTION_REMOVED)
    return _form(
        request,
        audit,
        form,
        title=f"Answer question {question.number}",
        submit_label="Save answer",
        apply=apply,
        success="Answer saved.",
        notes=[question.text],
        extra={"question": question},
        anchor="checklist-heading",
        unavailable=(
            QUESTION_REMOVED if question.removed_at else _recording_unavailable(audit, user)
        ),
        allowed=_may_record(user, audit),
        refusal=services.AUDITOR,
        gone=QUESTION_REMOVED,
        keep=_key(audit.pk, "question", question.pk, "answer"),
    )


# ------------------------------------------------------------------------------ findings


def _audit_and_finding(user, pk, finding_pk):
    audit = _audit_or_404(user, pk)
    finding = (
        Finding.objects.select_related("question", "recorded_by")
        .filter(pk=finding_pk, audit=audit)
        .first()
    )
    if finding is None:
        raise Http404("No such finding.")
    finding.code = finding_code(audit.number, finding.number)
    return audit, finding


def _finding_form(request, audit, finding=None):
    classes = services.classes_of(services.current_settings())
    questions = list(services.live_questions(audit).order_by("number"))
    initial = _revision(audit)
    if finding is not None:
        initial.update(
            statement=finding.statement,
            finding_class=services.class_choice(finding.finding_class, finding.needs_action),
            requirement=finding.requirement,
            evidence=finding.evidence,
            respond_by=finding.respond_by,
            question=finding.question_id,
        )
    else:
        question = request.GET.get("question")
        if question and question.isdigit():
            initial["question"] = int(question)
    return FindingForm(
        request.POST or None,
        classes=classes,
        questions=questions,
        current=(finding.finding_class, finding.needs_action) if finding is not None else None,
        initial=initial,
    ), classes


def _finding_values(data):
    name, rule = services.parse_choice(data["finding_class"])
    return {
        "statement": data["statement"],
        "finding_class": name,
        "class_rule": rule,
        "requirement": data["requirement"],
        "evidence": data["evidence"],
        "respond_by": data["respond_by"],
        "question": data["question"],
    }


@login_required
@_drawn_in_reading
def finding_add(request, pk):
    user = request.user
    audit = _audit_or_404(user, pk)
    form, classes = _finding_form(request, audit)
    unavailable = _recording_unavailable(audit, user)
    if not unavailable and not classes:
        unavailable = "A supervisor writes the laboratory's finding classes first."

    def apply(data):
        services.record_finding(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            **_finding_values(data),
            reason=data["reason"],
        )

    _explain_class(request, form)
    return _form(
        request,
        audit,
        form,
        title="Record finding",
        submit_label="Record finding",
        apply=apply,
        success="Finding recorded.",
        notes=[NO_PATIENT_NOTE],
        anchor="findings-heading",
        unavailable=unavailable,
        allowed=_may_record(user, audit),
        refusal=services.AUDITOR,
        keep=_key(audit.pk, "finding"),
    )


@login_required
@_drawn_in_reading
def finding_edit(request, pk, finding_pk):
    user = request.user
    audit, finding = _audit_and_finding(user, pk, finding_pk)
    form, _classes = _finding_form(request, audit, finding)
    unavailable = _recording_unavailable(audit, user) or (
        services.FINDING_GONE if finding.withdrawn_at else ""
    )

    def apply(data):
        services.update_finding(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            finding=finding,
            **_finding_values(data),
            reason=data["reason"],
        )

    _explain_class(request, form, finding=finding)
    return _form(
        request,
        audit,
        form,
        title=f"Edit finding {finding.code}",
        submit_label="Save finding",
        apply=apply,
        success="Finding saved.",
        notes=[NO_PATIENT_NOTE],
        anchor="findings-heading",
        unavailable=unavailable,
        allowed=_may_record(user, audit),
        refusal=services.AUDITOR,
        keep=_key(audit.pk, "finding", finding.pk, "edit"),
    )


@login_required
@_drawn_in_reading
def finding_withdraw(request, pk, finding_pk):
    user = request.user
    audit, finding = _audit_and_finding(user, pk, finding_pk)
    form = ReasonForm(request.POST or None, initial=_revision(audit))
    unavailable = _recording_unavailable(audit, user) or (
        services.FINDING_GONE if finding.withdrawn_at else ""
    )

    def apply(data):
        services.withdraw_finding(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            finding=finding,
            reason=data["reason"],
        )

    return _form(
        request,
        audit,
        form,
        title=f"Withdraw finding {finding.code}",
        submit_label="Withdraw finding",
        destructive=True,
        apply=apply,
        success="Finding withdrawn.",
        notes=[
            "It is kept, with the reason: the report lists it under Withdrawn before the report, "
            "and not among the findings."
        ],
        extra={"finding": finding},
        anchor="findings-heading",
        unavailable=unavailable,
        allowed=_may_record(user, audit),
        refusal=services.AUDITOR,
        keep=_key(audit.pk, "finding", finding.pk, "withdraw"),
    )


def _follow_up_unavailable(request, audit, finding):
    if audit.is_closed:
        return services.CLOSED
    if refusal := services.follow_up_refusal(audit, finding):
        return refusal
    if not modules.enabled_for(request, NC_MODULE):
        return services.NC_OFF
    return ""


@login_required
@_drawn_in_reading
def finding_link(request, pk, finding_pk):
    user = request.user
    audit, finding = _audit_and_finding(user, pk, finding_pk)
    form = LinkForm(request.POST or None, initial=_revision(audit))

    def apply(data):
        services.link_record(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            finding=finding,
            number=data["number"],
            reason=data["reason"],
        )

    return _form(
        request,
        audit,
        form,
        title=f"Link a record to {finding.code}",
        submit_label="Link record",
        apply=apply,
        success="Record linked.",
        notes=["The nonconformance or CAPA that answers this finding."],
        extra={"finding": finding},
        anchor=f"finding-{finding.number}",
        unavailable=_follow_up_unavailable(request, audit, finding),
        allowed=services.can_follow_up(user, audit),
        refusal=services.FOLLOWER,
    )


@login_required
@_drawn_in_reading
def finding_unlink(request, pk, finding_pk, link_pk):
    user = request.user
    audit, finding = _audit_and_finding(user, pk, finding_pk)
    # A link removed since is still found: a form posted from before is drawn again with
    # LINK_GONE and the reason typed.
    link = (
        FindingLink.objects.select_related("nonconformance", "capa", "added_by")
        .filter(pk=link_pk, finding=finding)
        .first()
    )
    if link is None:
        raise Http404("No such link.")
    link.record = link.nonconformance or link.capa
    form = ReasonForm(request.POST or None, initial=_revision(audit))
    unavailable = ""
    if link.removed_at is not None:
        unavailable = LINK_GONE
    elif audit.is_closed:
        unavailable = services.CLOSED
    elif refusal := services.follow_up_refusal(audit, finding, removing=True):
        unavailable = refusal
    elif not modules.enabled_for(request, NC_MODULE):
        unavailable = services.NC_OFF

    def apply(data):
        if link.removed_at:  # removed since the form was drawn: say so, keep the reason
            raise ValidationError(LINK_GONE)
        services.unlink_record(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            link=link,
            reason=data["reason"],
        )

    _name_removed(request, form, link.removed_at, LINK_GONE)
    return _form(
        request,
        audit,
        form,
        # A title that names nothing of the record: a form whose link left the reader's reach is
        # drawn again without it (gone).
        title=f"Remove a record from {finding.code}",
        submit_label="Remove record",
        destructive=True,
        apply=apply,
        success="Record removed.",
        notes=["The link is kept, with the reason, in the audit's history."],
        extra={"finding": finding, "link": link},
        anchor=f"finding-{finding.number}",
        unavailable=unavailable,
        allowed=services.can_follow_up(user, audit),
        refusal=services.FOLLOWER,
        gone=LINK_GONE,
        keep=_key(audit.pk, "link", link.pk, "remove"),
    )


def _finding_text(audit, finding):
    lines = [
        f"Audit finding {finding.code} ({finding.finding_class}): {finding.statement}",
        f"Requirement: {finding.requirement}",
        f"Evidence: {finding.evidence}",
    ]
    return "\n\n".join(lines)


@login_required
@_drawn_in_reading
def finding_nonconformance(request, pk, finding_pk):
    user = request.user
    audit, finding = _audit_and_finding(user, pk, finding_pk)
    supervisor = is_supervisor(user)
    form = OpenNonconformanceForm(
        request.POST or None,
        can_choose_owner=supervisor,
        initial={
            **_revision(audit),
            "title": f"{finding.code}: {finding.statement}"[:160],
            "laboratory": quality.active_laboratory(audit),
            "description": _finding_text(audit, finding)[:4000],
        },
    )

    def apply(data):
        nc = services.open_nonconformance(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            finding=finding,
            title=data["title"],
            description=data["description"],
            severity=data["severity"],
            area=data["area"],
            laboratory=data["laboratory"] if "laboratory" in request.POST else quality.UNCHANGED,
            owner=data.get("owner"),
            reason=data["reason"],
        )
        return reverse("nonconformance:detail", args=[nc.pk])

    return _form(
        request,
        audit,
        form,
        title=f"Raise a nonconformance for {finding.code}",
        submit_label="Raise nonconformance",
        apply=apply,
        success="Nonconformance raised and linked to the finding.",
        notes=["Its source is Audit finding. " + NO_PATIENT_NOTE],
        extra={"finding": finding},
        anchor=f"finding-{finding.number}",
        unavailable=_follow_up_unavailable(request, audit, finding),
        allowed=services.can_follow_up(user, audit),
        refusal=services.FOLLOWER,
        keep=_key(audit.pk, "finding", finding.pk, "nonconformance"),
    )


@login_required
@_drawn_in_reading
def finding_capa(request, pk, finding_pk):
    user = request.user
    audit, finding = _audit_and_finding(user, pk, finding_pk)
    form = OpenCapaForm(
        request.POST or None,
        initial={
            **_revision(audit),
            "title": f"{finding.code}: {finding.statement}"[:160],
            "laboratory": quality.active_laboratory(audit),
            "problem": _finding_text(audit, finding)[:4000],
        },
    )

    def apply(data):
        capa = services.open_capa(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            finding=finding,
            title=data["title"],
            problem=data["problem"],
            laboratory=data["laboratory"] if "laboratory" in request.POST else quality.UNCHANGED,
            owner=data.get("owner"),
            reason=data["reason"],
        )
        return reverse("nonconformance:capa-detail", args=[capa.pk])

    return _form(
        request,
        audit,
        form,
        title=f"Start a CAPA for {finding.code}",
        submit_label="Start CAPA",
        apply=apply,
        success="CAPA started and linked to the finding.",
        notes=["It is opened for Audit finding. " + NO_PATIENT_NOTE],
        extra={"finding": finding},
        anchor=f"finding-{finding.number}",
        unavailable=_follow_up_unavailable(request, audit, finding),
        allowed=services.can_follow_up(user, audit) and is_supervisor(user),
        refusal="A supervisor opens a CAPA.",
        keep=_key(audit.pk, "finding", finding.pk, "capa"),
    )


@login_required
@_drawn_in_reading
def finding_close(request, pk, finding_pk):
    user = request.user
    audit, finding = _audit_and_finding(user, pk, finding_pk)
    links = list(
        FindingLink.objects.select_related("nonconformance", "capa")
        .filter(finding=finding, removed_at__isnull=True)
        .order_by("added_at", "pk")
    )
    for link in links:
        link.record = link.nonconformance or link.capa
    form = CloseFindingForm(request.POST or None, initial=_revision(audit))
    unavailable = services.CLOSED if audit.is_closed else ""
    unavailable = unavailable or services.finding_close_refusal(audit, finding, linked=bool(links))

    def apply(data):
        services.close_finding(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            finding=finding,
            note=data["note"],
            reason=data["reason"],
        )

    return _form(
        request,
        audit,
        form,
        title=f"Close finding {finding.code}",
        submit_label="Close finding",
        apply=apply,
        success="Finding closed.",
        extra={"finding": finding, "links": links, "closing": True},
        anchor=f"finding-{finding.number}",
        unavailable=unavailable,
        allowed=services.can_close_findings(user, audit),
        refusal=services.CLOSER,
        keep=_key(audit.pk, "finding", finding.pk, "close"),
    )


# ------------------------------------------------------------------------------ signing


@login_required
@_drawn_in_reading
def prepare_report(request, pk):
    user = request.user
    audit = _audit_or_404(user, pk)
    facts = services.report_facts(audit, user)
    form = PrepareReportForm(
        request.POST if request.method == "POST" else None,
        initial={
            **_revision(audit),
            "summary": audit.summary,
            "shown_digest": services.facts_digest(facts, user),
        },
    )

    def save(data):
        services.prepare_report(actor=user, audit=audit, **data)

    return _form(
        request,
        audit,
        form,
        title="Prepare report",
        submit_label="Save report",
        apply=save,
        success="Report prepared.",
        keep=_key(pk, "report"),
        allowed=services.is_lead(user, audit) and services.can_conduct(user),
        refusal=services.PREPARER,
        unavailable=services.report_refusal(audit),
        extra={
            "facts": facts,
            "file_scans": _file_scans(selectors.audit_files(audit)),
        },
    )


def _report_reading(user, pk):
    audit = _audit_or_404(user, pk)
    facts = services.prepared_facts(audit, user)
    allowed = services.report_signer(user, audit)
    unavailable = services.report_refusal(audit) or (
        services.approval_refusal(user, audit)
        if services.prepared(audit)
        else services.PREPARE_FIRST
    )
    return Closing(
        record=audit,
        facts=facts,
        signer=user,
        unavailable=unavailable,
        allowed=allowed,
        url=_audit_url(audit),
    )


@login_required
@_drawn_in_reading
def audit_report(request, pk):
    user = request.user

    def sign(audit, data, proof, request_ref):
        services.sign_report(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            proof=proof,
            shown_digest=data["shown_digest"],
            request_ref=request_ref,
            reason=data["reason"],
        )

    return _closing_response(
        request,
        partial(_report_reading, user, pk),
        form_class=ReportSignForm,
        close=sign,
        stale=services.STALE,
        refusal=services.SIGNER,
        success="Report signed.",
        keep="",
        template="internal_audits/sign.html",
        context=lambda state: {
            "audit": state.record,
            "file_scans": _file_scans(selectors.audit_files(state.record)),
            "page_title": "Sign report",
            "submit_label": "Sign report",
            "meaning": "Approved",
            "acknowledging": False,
            "crumbs": _crumbs(state.record, "Sign report"),
        },
    )


def _acknowledgement_reading(user, pk):
    audit = _audit_or_404(user, pk)
    report = services.report_sign_off(audit)
    facts = services.acknowledgement_facts(audit, report, user) if report is not None else {}
    return Closing(
        record=audit,
        facts=facts,
        signer=user,
        unavailable=services.acknowledge_refusal(user, audit)
        if audit.manager_id == user.pk
        else ("" if report else "The report is acknowledged once it is signed."),
        allowed=audit.manager_id == user.pk,
        url=_audit_url(audit),
    )


@login_required
@_drawn_in_reading
def audit_acknowledge(request, pk):
    user = request.user

    def sign(audit, data, proof, request_ref):
        services.acknowledge(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            proof=proof,
            shown_digest=data["shown_digest"],
            request_ref=request_ref,
            reason=data["reason"],
        )

    return _closing_response(
        request,
        partial(_acknowledgement_reading, user, pk),
        form_class=AcknowledgeForm,
        close=sign,
        stale=services.STALE,
        refusal=services.ACKNOWLEDGER,
        success="Report acknowledged.",
        keep="",
        template="internal_audits/sign.html",
        context=lambda state: {
            "audit": state.record,
            "file_scans": _file_scans(selectors.audit_files(state.record)),
            "page_title": "Acknowledge report",
            "submit_label": "Acknowledge report",
            "meaning": "Acknowledged",
            "acknowledging": True,
            "report_sign_off": _sign_off(state.record),
            "crumbs": _crumbs(state.record, "Acknowledge report"),
        },
    )


# ------------------------------------------------------------------------------ finding classes


@login_required
@_drawn_in_reading
def classes_page(request):
    user = request.user
    selectors.staff_audits(user)  # 404 while the module is off; 403 for a non-staff reader
    row = services.current_settings()
    can_keep = is_supervisor(user)
    form = ClassesForm(
        request.POST or None,
        initial={
            "expected_revision": row.revision,
            "action_classes": "\n".join(row.action_classes),
            "other_classes": "\n".join(row.other_classes),
        },
    )
    if request.method == "POST":
        if not can_keep and not _posted_earlier(request, row.revision):
            raise PermissionDenied(services.SETTINGS_KEEPER)
        if form.is_valid():
            data = form.cleaned_data
            try:
                services.save_settings(
                    actor=user,
                    expected_revision=data["expected_revision"],
                    action_classes=data["action_classes"],
                    other_classes=data["other_classes"],
                    reason=data.get("reason", ""),
                )
            except ValidationError as exc:
                _errors(form, exc)
            except PermissionDenied as exc:
                if not _still_staff(user):
                    raise
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Finding classes saved.")
                return redirect(reverse("internal_audits:classes"))
    response = render(
        request,
        "internal_audits/classes.html",
        {
            "form": form,
            "page_title": CLASSES_TITLE,
            "can_keep": can_keep,
            "settings_row": row,
            "action_classes": row.action_classes,
            "other_classes": row.other_classes,
        },
    )
    add_never_cache_headers(response)
    return response


# ------------------------------------------------------------------------------ what was examined

EXAMINED_TITLE = "What was examined"
NO_PATIENT_FILES_NOTE = NO_PATIENT_FILES
KEPT_AS_ADDED = (
    "A file is kept as added: it cannot be changed or deleted. A supervisor can withdraw it with "
    "a reason."
)
NO_PERSON_RECORD = (
    "Records of a patient, research participant or donor cannot be listed: refer to the order, "
    "sample or report instead."
)
DOWNLOADS_REFUSAL = "Who downloaded an audit's files is for supervisors."


def _examined_kinds(request):
    """The kinds offered by number: a ticket always, a nonconformance or CAPA and a controlled
    document while their modules are on, in the request's one reading of the switches."""
    kinds = ["ticket"]
    if modules.enabled_for(request, NC_MODULE):
        kinds.append("quality")
    if modules.enabled_for(request, services.DOCUMENTS_MODULE):
        kinds.append("document")
    return kinds


def _explain_kind(request, form, kinds):
    """An Add form posted with a kind whose module was switched off since it was drawn says so,
    rather than that the choice is not valid: the message is added before the form is checked, so
    nothing is saved and the typing is kept (the service refuses it with the same message)."""
    if request.method != "POST":
        return
    kind = request.POST.get("kind", "")
    if kind in kinds or kind not in ("quality", "document"):
        return
    # In place of the field's own "Select a valid choice" (the form is checked here first).
    form.errors["kind"] = form.error_class(
        [services.NC_OFF_EXAMINED if kind == "quality" else services.DOCUMENTS_OFF],
        renderer=form.renderer,
    )


def _examining_unavailable(audit, user):
    """Why the reader cannot add to or remove from what was examined now ("" when they can, for a
    reader the view allows): the audit's state first, then their own statement."""
    return services.examined_refusal(audit) or _recording_unavailable(audit, user)


@login_required
@_drawn_in_reading
def examined_add(request, pk):
    user = request.user
    audit = _audit_or_404(user, pk)
    kinds = _examined_kinds(request)
    form = ExaminedForm(request.POST or None, kinds=kinds, initial=_revision(audit))
    _explain_kind(request, form, kinds)

    def apply(data):
        services.add_examined(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            kind=data["kind"],
            number=data["number"],
            note=data["note"],
            reason=data["reason"],
        )

    return _form(
        request,
        audit,
        form,
        title="Add what was examined",
        submit_label="Add",
        apply=apply,
        success="Added to what was examined.",
        notes=[
            "Only a ticket you can open can be listed. Each reader sees the tickets they can open."
        ],
        anchor="examined-heading",
        unavailable=_examining_unavailable(audit, user),
        allowed=_may_record(user, audit),
        refusal=services.AUDITOR,
        keep=_key(audit.pk, "examined"),
    )


@login_required
@_drawn_in_reading
def examined_record(request, pk):
    from nonconformance.views import _no_systems

    user = request.user
    audit = _audit_or_404(user, pk)
    form = ExaminedRecordForm(request.POST or None, initial=_revision(audit))

    def apply(data):
        services.link_examined_record(
            actor=user, audit=audit, expected_revision=data.pop("expected_revision"), **data
        )

    return _form(
        request,
        audit,
        form,
        title="Add a record in another system",
        submit_label="Add record",
        apply=apply,
        success="Record added to what was examined.",
        notes=[NO_PERSON_RECORD],
        anchor="examined-heading",
        unavailable=_examining_unavailable(audit, user) or _no_systems(),
        allowed=_may_record(user, audit),
        refusal=services.AUDITOR,
        keep=_key(audit.pk, "examined-record"),
    )


def _audit_and_examined(user, pk, item_pk):
    """The audit and one of its records examined, a removed one included (a form opened before
    its removal is drawn again, when posted, with that message and the typing kept). A ticket only
    where the reader may open it now: 404 otherwise, as if it were not there."""
    audit = _audit_or_404(user, pk)
    row = selectors.examined_rows(user, audit).filter(pk=item_pk).first()
    if row is None:
        raise Http404("No such record examined.")
    row.code = services.examined_code(row)
    return audit, row


def _module_unavailable(request, row):
    """Why a record examined cannot be removed while its module is off ("" otherwise)."""
    if row.kind in (ExaminedKind.NONCONFORMANCE, ExaminedKind.CAPA):
        if not modules.enabled_for(request, NC_MODULE):
            return services.NC_OFF_EXAMINED
    if row.kind == ExaminedKind.DOCUMENT and not modules.enabled_for(
        request, services.DOCUMENTS_MODULE
    ):
        return services.DOCUMENTS_OFF
    return ""


@login_required
@_drawn_in_reading
def examined_remove(request, pk, item_pk):
    user = request.user
    audit, row = _audit_and_examined(user, pk, item_pk)
    form = ReasonForm(request.POST or None, initial=_revision(audit))
    unavailable = (
        services.EXAMINED_GONE
        if row.removed_at
        else _examining_unavailable(audit, user) or _module_unavailable(request, row)
    )

    def apply(data):
        if row.removed_at:  # removed since the form was drawn: say so, keep the reason
            raise ValidationError(services.EXAMINED_GONE)
        services.remove_examined(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            examined=row,
            reason=data["reason"],
        )

    _name_removed(request, form, row.removed_at, services.EXAMINED_GONE)
    return _form(
        request,
        audit,
        form,
        # A title that names nothing of the record: a form whose record left the reader's reach
        # is drawn again without it (gone).
        title="Remove from what was examined",
        submit_label="Remove",
        destructive=True,
        apply=apply,
        success="Removed from what was examined.",
        notes=["It stays in the audit's history, with your reason."],
        extra={"examined": row},
        anchor="examined-heading",
        unavailable=unavailable,
        allowed=_may_record(user, audit),
        refusal=services.AUDITOR,
        gone=services.EXAMINED_GONE,
        keep=_key(audit.pk, "examined", row.pk, "remove"),
    )


@login_required
@_drawn_in_reading
def files_add(request, pk):
    user = request.user
    audit = _audit_or_404(user, pk)
    form = AuditFilesForm(request.POST or None, request.FILES or None, initial=_revision(audit))

    def apply(data):
        services.add_files(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            description=data["description"],
            files=data["files"],
            reason=data["reason"],
        )

    return _form(
        request,
        audit,
        form,
        title="Add files",
        submit_label="Add files",
        apply=apply,
        success="Files added to what was examined.",
        notes=[NO_PATIENT_FILES_NOTE, KEPT_AS_ADDED],
        extra={"multipart": True},
        anchor="files-heading",
        unavailable=_examining_unavailable(audit, user),
        allowed=_may_record(user, audit),
        refusal=services.AUDITOR,
        keep=_key(audit.pk, "files"),
    )


def _audit_and_file(user, pk, file_pk):
    audit = _audit_or_404(user, pk)
    audit_file = (
        AuditFile.objects.select_related("added_by", "withdrawn_by")
        .filter(pk=file_pk, audit=audit)
        .first()
    )
    if audit_file is None:
        raise Http404("No such file.")
    return audit, audit_file


@login_required
@_drawn_in_reading
def file_withdraw(request, pk, file_pk):
    user = request.user
    audit, audit_file = _audit_and_file(user, pk, file_pk)
    form = WithdrawAuditFileForm(request.POST or None, initial=_revision(audit))

    def apply(data):
        services.withdraw_file(
            actor=user,
            audit=audit,
            expected_revision=data["expected_revision"],
            audit_file=audit_file,
            reason=data["reason"],
        )

    return _form(
        request,
        audit,
        form,
        title="Withdraw file",
        submit_label="Withdraw file",
        destructive=True,
        apply=apply,
        success="File withdrawn.",
        extra={"audit_file": audit_file},
        anchor="files-heading",
        unavailable=("This file was already withdrawn." if audit_file.withdrawn_at else ""),
        allowed=is_supervisor(user),
        refusal=services.FILE_WITHDRAWER,
        keep=_key(audit.pk, "file", audit_file.pk, "withdraw"),
    )


@never_cache
@login_required
@require_GET
def file_download(request, pk, file_pk):
    """Download one of an audit's files (attachments.downloads). The account, its role and the
    file, withdrawn or not, are read in one reading, so the decision and the bytes sent agree.
    Each download is recorded (AuditFileDownload), never with the file's name or content."""
    try:
        with one_reading():
            account = reading_account(request)
            audit_file = selectors.readable_file(account, pk, file_pk)
            data = selectors.file_bytes(audit_file)
    except AuditFile.DoesNotExist as error:
        raise Http404("No such file.") from error
    # Recorded with the answer (core.access.keep): not written when the answer fails, and the file
    # is not sent when the record cannot be written.
    access.keep(
        request,
        AuditFileDownload(
            account_id=account.pk,
            audit_id=audit_file.audit_id,
            file_id=audit_file.pk,
            request_ref=getattr(request, "request_id", "") or "",
        ),
    )
    return file_response(
        data,
        content_type=audit_file.content_type,
        size=audit_file.size,
        filename=audit_file.download_name,
    )


@never_cache
@login_required
@require_GET
def file_downloads(request, pk):
    """Who downloaded the audit's files (supervisors): each download, newest first, a fixed 25 per
    page. The role, the audit and the downloads come from one reading."""
    with one_reading():
        account = reading_account(request)
        audit = _audit_or_404(account, pk)
        if not is_supervisor(account):
            raise PermissionDenied(DOWNLOADS_REFUSAL)
        # Every page of one reading is drawn as of the first: the pager's links carry `upto`, never
        # beyond the newest download now (0: as of before the first).
        newest = selectors.newest_download(audit)
        upto = whole_number(request.GET.get("upto"))
        upto = newest if upto is None else min(upto, newest)
        query = request.GET.copy()
        query["upto"] = str(upto)
        request.GET = query
        return render(
            request,
            "internal_audits/file_downloads.html",
            {
                "page_title": f"Who downloaded the files of {audit.number}",
                "audit": audit,
                "page_obj": selectors.downloads_page(audit, request.GET.get("page"), upto),
                "record_url": _audit_url(audit, "files-heading"),
                "crumbs": _crumbs(audit, "Who downloaded its files"),
            },
        )
