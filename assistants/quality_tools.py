"""Staff quality lookups. Read the record itself, never its files, history, ticket
references, records examined, sign-offs or the people named on it.
"""

from datetime import date

from django.core.exceptions import PermissionDenied
from django.db.models import F, OuterRef, Subquery

from core.modules import ModuleOff
from documents import reading
from documents import selectors as documents
from documents.models import DocumentType
from documents.services import laboratory_today
from internal_audits import selectors as audits
from internal_audits.models import AuditStatus, finding_code
from nonconformance import capa_selectors as capas
from nonconformance import selectors as nonconformances
from nonconformance.models import (
    ActionStatus,
    CapaActionKind,
    CapaActionState,
    CapaOrigin,
    CapaStatus,
    Severity,
    Source,
    Status,
)

from .models import Disclosure, Group
from .schema import Context, Field, Result, Tool, Unavailable

FACTS = Disclosure.FACTS
TEXT = Disclosure.TEXT
NUMBER = {
    "type": "string",
    "minLength": 1,
    "maxLength": 40,
    "description": "Exact record number, including any prefix.",
}
ACTION_ID = {
    "type": "integer",
    "minimum": 1,
    "maximum": 9223372036854775807,
    "description": "Action ID from the action list.",
}
TEAM = {"type": "string", "minLength": 1, "maxLength": 80, "description": "Exact team name."}
MINE = {"type": "boolean", "description": "If true, use the Mine view."}
OVERDUE = {"type": "boolean", "description": "If true, only open actions past their due date."}


def _choice(label, choices):
    return {"type": "string", "description": label, "enum": choices.values}


def _nonconformances(user, args):
    rows = nonconformances.staff_nonconformances(user)
    if args.get("mine"):
        rows = nonconformances.mine(nonconformances.active(rows), user)
    return rows.order_by("-raised_at", "-pk")


def _capas(user, args):
    rows = capas.staff_capas(user)
    if args.get("mine"):
        rows = capas.mine(capas.active(rows), user)
    return rows.order_by("-raised_at", "-pk")


def _nc_actions(user, args):
    rows = nonconformances.staff_actions(user)
    if args.get("mine"):
        rows = rows.filter(assignee=user, status=ActionStatus.OPEN)
    if args.get("overdue"):
        rows = nonconformances.overdue(rows)
    return rows.annotate(
        number=F("nonconformance__number"), page_id=F("nonconformance_id")
    ).order_by("due_on", "pk")


def _capa_actions(user, args):
    rows = capas.staff_actions(user)
    if args.get("mine"):
        rows = rows.filter(owner=user, state__in=capas.UNFINISHED)
    if args.get("overdue"):
        rows = capas.overdue_actions(rows)
    return rows.annotate(number=F("capa__number"), page_id=F("capa_id")).order_by("due_on", "pk")


def _documents(user, args, *, to_read=False):
    today = laboratory_today()
    rows = documents.not_retired(documents.staff_documents(user), today)
    rows = documents.with_current(rows, today).filter(current_id__isnull=False)
    rows = documents.with_review(rows, today).annotate(team_name=F("owner_team__name"))
    if args.get("review_due"):
        rows = documents.review_due(rows)
    if to_read:
        waiting = reading.to_read(user, today).filter(version_id=OuterRef("current_id"))
        rows = rows.annotate(asked_on=Subquery(waiting.values("asked_on")[:1]))
        return rows.filter(asked_on__isnull=False).order_by("asked_on", "number", "pk")
    return rows.order_by("number", "pk")


def _to_read(user, args):
    return _documents(user, args, to_read=True)


def _audits(user, args):
    rows = audits.staff_audits(user)
    if args.get("mine"):
        rows = audits.mine(audits.active(rows), user)
    return rows.annotate(team_name=F("team__name")).order_by("-planned_from", "-pk")


def _columns(rows, fields, classes):
    """Read only declared model columns. A page number or team name can also
    come from an annotation, without loading the entire related record.
    """
    names = [
        name for name, field in fields.items() if field.disclosure in classes and name != "url"
    ]
    columns = [f.attname for f in rows.model._meta.concrete_fields if f.attname in names]
    return rows.only(*columns), names


def _row(record, names, url):
    data = {"url": url}
    for name in names:
        value = getattr(record, name)
        data[name] = value.isoformat() if isinstance(value, date) else value
    return data


def _page(rows, offset, limit):
    page = list(rows[offset : offset + limit + 1])
    return page[:limit], offset + limit if len(page) > limit else None


def _findings(context, audit, data, offset):
    rows = audits.staff_findings(context.user).filter(audit=audit, withdrawn_at__isnull=True)
    rows, names = _columns(rows.order_by("number"), FINDING, context.classes)
    page, following = _page(rows, offset, 50)
    data["findings"] = []
    for item in page:
        finding = _row(item, names, data["url"])
        finding["number"] = finding_code(audit.number, item.number)
        data["findings"].append(finding)
    data["findings_next_offset"] = following


def _filtered(rows, args):
    if "number" in args:
        rows = rows.filter(number__iexact=args["number"])
    if "team" in args:
        rows = rows.filter(team_name__iexact=args["team"])
    exact = ("id", "status", "severity", "source", "origin", "kind", "state", "doc_type")
    return rows.filter(**{key: args[key] for key in exact if key in args})


def _lookup(query, route, fields, *, many=False, findings=False):
    def read(context: Context, arguments: dict) -> Result:
        try:
            rows = _filtered(query(context.user, arguments), arguments)
            rows, names = _columns(rows, fields, context.classes)

            def render(record):
                page_id = getattr(record, "page_id", record.pk)
                return _row(record, names, context.url(route, page_id))

            if many:
                page, following = _page(rows, arguments["offset"], arguments["limit"])
                return Result([render(item) for item in page], next_offset=following)
            record = rows.first()
            if record is None:
                raise Unavailable()
            data = render(record)
            if findings:
                _findings(context, record, data, arguments.get("findings_offset", 0))
            return Result(data, record=record)
        except ModuleOff, PermissionDenied:
            raise Unavailable() from None

    return read


QUALITY = {
    "url": Field("Record page", FACTS),
    "number": Field("Record number", FACTS),
    "title": Field("Title", TEXT),
    "raised_at": Field("Raised", FACTS),
    "status": Field("Status", FACTS),
}
DECISIONS = {
    "root_cause": Field("Root cause", TEXT),
    "effectiveness": Field("Effectiveness result", FACTS),
    "effectiveness_note": Field("Effectiveness note", TEXT),
    "closed_at": Field("Closed", FACTS, nullable=True),
    "closure_note": Field("Closing note", TEXT),
}
NC = {
    **QUALITY,
    "source": Field("Source", FACTS),
    "severity": Field("Severity", FACTS),
}
NC_DETAIL = {
    **NC,
    **DECISIONS,
    "area": Field("Area or section", TEXT),
    "description": Field("What happened", TEXT),
    "containment": Field("Containment", TEXT),
    "similar_cases": Field("Similar cases", TEXT),
    "impact": Field("Decision on reported results", FACTS),
    "impact_assessment": Field("Impact assessment", TEXT),
}
CAPA = {**QUALITY, "origin": Field("Opened for", FACTS)}
CAPA_DETAIL = {
    **CAPA,
    **DECISIONS,
    "problem": Field("Problem statement", TEXT),
    "extent": Field("Extent", TEXT),
    "risk_level": Field("Risk level", TEXT),
    "risk_reasoning": Field("Risk assessment", TEXT),
    "root_cause_method": Field("Root cause method", TEXT),
    "approved_revision": Field("Last approved plan revision", FACTS, "integer"),
    "plan_changed": Field("Unapproved plan changes", FACTS, "boolean"),
    "check_plan": Field("Effectiveness check plan", TEXT),
    "check_from": Field("Check from", FACTS, nullable=True),
}
ACTION = {
    "url": Field("Parent record page", FACTS),
    "number": Field("Parent record number", FACTS),
    "id": Field("Action ID", FACTS, "integer"),
    "description": Field("Action", TEXT),
    "due_on": Field("Due date", FACTS),
}
FINISH = {
    "finished_at": Field("Finished", FACTS, nullable=True),
    "finish_note": Field("Finish note", TEXT),
}
NC_ACTION = {**ACTION, "status": Field("Action status", FACTS)}
CAPA_ACTION = {
    **ACTION,
    "kind": Field("Kind of action", FACTS),
    "state": Field("Action status", FACTS),
}
CAPA_ACTION_DETAIL = {
    **CAPA_ACTION,
    **FINISH,
    "done_when": Field("Completion criteria", TEXT),
    "verified_at": Field("Verified", FACTS, nullable=True),
    "verification_note": Field("Verification note", TEXT),
}
DOCUMENT = {
    "url": Field("Document page", FACTS),
    "number": Field("Document number", FACTS),
    "title": Field("Title", TEXT),
    "doc_type": Field("Document type", FACTS),
    "team_name": Field("Owner team", FACTS),
    "current_label": Field("Version in effect", FACTS),
    "current_from": Field("Effective from", FACTS),
    "review_months": Field("Review period in months", FACTS, "integer", nullable=True),
    "last_review_on": Field("Last review", FACTS, nullable=True),
    "next_review": Field("Next review", FACTS, nullable=True),
    "review_code": Field("Review status", FACTS),
}
TO_READ = {**DOCUMENT, "asked_on": Field("Asked to read from", FACTS)}
AUDIT = {
    "url": Field("Audit page", FACTS),
    "number": Field("Audit number", FACTS),
    "title": Field("Title", TEXT),
    "team_name": Field("Team responsible", FACTS),
    "status": Field("Status", FACTS),
    "planned_from": Field("Planned from", FACTS),
    "planned_to": Field("Planned to", FACTS),
}
AUDIT_DETAIL = {
    **AUDIT,
    "areas": Field("Areas audited", TEXT),
    "processes": Field("Processes audited", TEXT),
    "requirements": Field("Requirements and documents audited", TEXT),
    "criteria": Field("Audit criteria", TEXT),
    "summary": Field("Summary and conclusions", TEXT),
    "reported_at": Field("Reported", FACTS, nullable=True),
    "closed_at": Field("Closed", FACTS, nullable=True),
}
FINDING = {
    "url": Field("Audit page", FACTS),
    "number": Field("Finding number", FACTS),
    "finding_class": Field("Finding class", FACTS),
    "needs_action": Field("Needs corrective action", FACTS, "boolean"),
    "respond_by": Field("Response due", FACTS, nullable=True),
    "closed_at": Field("Closed", FACTS, nullable=True),
    "statement": Field("What was found", TEXT),
    "requirement": Field("Requirement", TEXT),
    "evidence": Field("Evidence", TEXT),
    "closure_note": Field("Closing note", TEXT),
}


def _pair(
    name,
    title,
    group,
    route,
    query,
    fields,
    detail,
    filters,
    order,
    *,
    action=False,
    findings=False,
):
    """The list and detail use the same page selector, address and record fields."""
    key = "id" if action else "number"
    arguments = {key: ACTION_ID if action else NUMBER}
    answer = detail
    identifier = "action ID" if action else "number"
    description = f"Open one {title} by {identifier}."
    if findings:
        arguments["findings_offset"] = {
            "type": "integer",
            "minimum": 0,
            "maximum": 2147483647,
            "description": "Skip this many findings.",
        }
        answer = {
            **detail,
            "findings": Field("Findings", FACTS, "object", children=FINDING, many=True),
            "findings_next_offset": Field("Next findings offset", FACTS, "integer", nullable=True),
        }
        description += " Includes up to 50 findings in number order, excluding withdrawals."
    return (
        Tool(
            f"search_{name}s",
            f"Find {title}s",
            f"List {title}s {order}.",
            group,
            "staff",
            {"number": NUMBER, **filters},
            fields,
            _lookup(query, route, fields, many=True),
            many=True,
        ),
        Tool(
            f"get_{name}",
            f"Open one {title}",
            description,
            group,
            "staff",
            arguments,
            answer,
            _lookup(query, route, detail, findings=findings),
            required=(key,),
        ),
    )


NC_PAGE = "nonconformance:detail"
CAPA_PAGE = "nonconformance:capa-detail"
DOCUMENT_PAGE = "documents:detail"
LATEST = "by time raised, newest first, then descending record ID"
DUE = "by due date, earliest first, then action ID. Number filters the parent record"
TOOLS = (
    *_pair(
        "nonconformance",
        "nonconformance",
        Group.NONCONFORMANCE,
        NC_PAGE,
        _nonconformances,
        NC,
        NC_DETAIL,
        {
            "status": _choice("Status", Status),
            "source": _choice("Source", Source),
            "severity": _choice("Severity", Severity),
            "mine": MINE,
        },
        LATEST,
    ),
    *_pair(
        "nonconformance_action",
        "nonconformance action",
        Group.NONCONFORMANCE,
        NC_PAGE,
        _nc_actions,
        NC_ACTION,
        {**NC_ACTION, **FINISH},
        {"status": _choice("Action status", ActionStatus), "mine": MINE, "overdue": OVERDUE},
        DUE,
        action=True,
    ),
    *_pair(
        "capa",
        "CAPA",
        Group.NONCONFORMANCE,
        CAPA_PAGE,
        _capas,
        CAPA,
        CAPA_DETAIL,
        {
            "status": _choice("Status", CapaStatus),
            "origin": _choice("Opened for", CapaOrigin),
            "mine": MINE,
        },
        LATEST,
    ),
    *_pair(
        "capa_action",
        "CAPA action",
        Group.NONCONFORMANCE,
        CAPA_PAGE,
        _capa_actions,
        CAPA_ACTION,
        CAPA_ACTION_DETAIL,
        {
            "state": _choice("Action status", CapaActionState),
            "kind": _choice("Kind of action", CapaActionKind),
            "mine": MINE,
            "overdue": OVERDUE,
        },
        DUE,
        action=True,
    ),
    *_pair(
        "document",
        "controlled document",
        Group.DOCUMENTS,
        DOCUMENT_PAGE,
        _documents,
        DOCUMENT,
        DOCUMENT,
        {
            "doc_type": _choice("Document type", DocumentType),
            "team": TEAM,
            "review_due": {
                "type": "boolean",
                "description": "If true, only reviews needing attention.",
            },
        },
        "in effect today, in document number order",
    ),
    Tool(
        "list_to_read",
        "My To read list",
        "List my outstanding reading requests by date asked, oldest first, then document number.",
        Group.DOCUMENTS,
        "staff",
        {},
        TO_READ,
        _lookup(_to_read, DOCUMENT_PAGE, TO_READ, many=True),
        many=True,
    ),
    *_pair(
        "internal_audit",
        "internal audit",
        Group.AUDITS,
        "internal_audits:detail",
        _audits,
        AUDIT,
        AUDIT_DETAIL,
        {"status": _choice("Status", AuditStatus), "team": TEAM, "mine": MINE},
        "by planned start date, latest first, then descending audit ID",
        findings=True,
    ),
)
