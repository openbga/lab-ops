"""Decisions on the reader's quality records and overdue work across the laboratory."""

from django.db.models import CharField, OuterRef, Subquery
from django.db.models.functions import Cast

from accounts.roles import AUDIT_CAPABILITY, SOFTWARE_RELEASE_CAPABILITY, VALIDATION_PLAN_CAPABILITY
from documents.models import APPROVER_CAPABILITIES, Version, VersionState
from documents.services import REVIEW_DUE_DAYS
from nonconformance.models import CapaActionExtension, CapaStatus, ExtensionState

from .models import AuditEvent


def _supervisor(reading):
    return "supervisor" in reading.roles


def _approver(reading):
    return reading.capabilities.intersection(APPROVER_CAPABILITIES.values())


def _quality_duties(reading):
    return _supervisor(reading) or _approver(reading) or AUDIT_CAPABILITY in reading.capabilities


def _software_duties(reading):
    return _supervisor(reading) or bool(
        reading.capabilities.intersection((VALIDATION_PLAN_CAPABILITY, SOFTWARE_RELEASE_CAPABILITY))
    )


def _audience(reading):
    return (reading.modules.get("labeval") and _software_duties(reading)) or (
        _quality_duties(reading)
        and any(
            reading.modules.get(key) for key in ("nonconformance", "documents", "internal_audits")
        )
    )


def _sent_for_approval(reading):
    # A returned plan can be submitted again. Edits after submission do not reset its age.
    sent = AuditEvent.objects.filter(
        object_type="nonconformance.capa",
        object_id=Cast(OuterRef("pk"), CharField()),
        action="capa.plan_submitted",
    )
    return Subquery(sent.order_by("-occurred_at").values("occurred_at")[:1])


def _asked_at(reading):
    waiting = CapaActionExtension.objects.filter(action=OuterRef("pk"), state=ExtensionState.ASKED)
    return Subquery(waiting.values("asked_at")[:1])


def _submitted_at(reading):
    waiting = Version.objects.filter(document=OuterRef("pk"), state=VersionState.IN_REVIEW)
    return Subquery(waiting.values("submitted_at")[:1])


def _documents(reading):
    from documents import services, views

    types = services.approvable_types(reading.user, reading.capabilities)
    return views.document_list_query(reading.user, reading.today, types, _supervisor(reading))


def details(reading, params):
    return {
        "quality": _quality_duties(reading) and reading.modules.get("nonconformance"),
        "audits": _quality_duties(reading) and reading.modules.get("internal_audits"),
    }


def board():
    from internal_audits import views as audits
    from nonconformance import capa_views, recurrence_views, trend_views, views

    from .dashboards import Dashboard, Row, Section, software_reviews

    def actions(reading):
        return capa_views.action_list_query(reading.user, reading.today)

    decisions = (
        Row(
            key="unowned",
            label="Nonconformances without an owner",
            area="nonconformance",
            module="nonconformance",
            audience=_supervisor,
            route="nonconformance:list",
            params=lambda r: {"show": "unowned"},
            query=lambda r: views.nonconformance_list_query(r.user, r.today),
            definition=lambda r: "Open nonconformances that need a supervisor to choose an owner.",
            icon="person-circle",
            tone="hold",
            unit=("nonconformance", "nonconformances"),
            oldest=lambda r: "raised_at",
            oldest_label="First raised",
        ),
        Row(
            key="plan-approval",
            label="CAPA plans awaiting approval",
            area="nonconformance",
            module="nonconformance",
            audience=_supervisor,
            route="nonconformance:capa-list",
            params=lambda r: {"status": CapaStatus.PLAN_APPROVAL},
            query=lambda r: capa_views.capa_list_query(r.user, r.today),
            definition=lambda r: (
                "Plans sent to a supervisor for approval or return. The wait starts at the "
                "latest submission."
            ),
            icon="list-check",
            tone="hold",
            unit=("plan", "plans"),
            oldest=_sent_for_approval,
            oldest_label="Oldest submission",
        ),
        Row(
            key="verify",
            label="CAPA actions for me to verify",
            area="nonconformance",
            module="nonconformance",
            audience=_quality_duties,
            route="nonconformance:capa-action-list",
            params=lambda r: {"show": "verify-mine"},
            query=actions,
            definition=lambda r: (
                "Done actions on open CAPAs you own or supervise. Someone else verifies "
                "actions you own or marked done."
            ),
            icon="check2",
            tone="hold",
            unit=("action", "actions"),
            oldest=lambda r: "finished_at",
            oldest_label="First marked done",
        ),
        Row(
            key="extension",
            label="Requests for more time",
            area="nonconformance",
            module="nonconformance",
            audience=_supervisor,
            route="nonconformance:capa-action-list",
            params=lambda r: {"show": "decide-mine"},
            query=actions,
            definition=lambda r: (
                "Pending requests for more time on a CAPA action. Another supervisor decides "
                "on your own actions and requests you made."
            ),
            icon="clock-history",
            tone="hold",
            unit=("request", "requests"),
            oldest=_asked_at,
            oldest_label="First asked",
        ),
        Row(
            key="trends",
            label="Trends awaiting a CAPA decision",
            area="nonconformance",
            module="nonconformance",
            audience=_supervisor,
            route="nonconformance:trend-list",
            params=lambda r: {},
            query=lambda r: trend_views.trend_list_query(r.user),
            definition=lambda r: (
                "Trends reached for which a supervisor has yet to record a CAPA decision."
            ),
            icon="list-check",
            tone="hold",
            unit=("trend", "trends"),
            oldest=lambda r: "reached_at",
            oldest_label="First reached",
        ),
        Row(
            key="recurrences",
            label="Possible recurrences to decide",
            area="nonconformance",
            module="nonconformance",
            audience=_quality_duties,
            route="nonconformance:recurrence-list",
            params=lambda r: {} if _supervisor(r) else {"show": "mine"},
            query=lambda r: recurrence_views.recurrence_list_query(r.user),
            definition=lambda r: (
                "Possible recurrences waiting for a decision by the CAPA owner or a "
                "supervisor. Supervisors see all, others only their own CAPAs."
            ),
            icon="exclamation-triangle",
            tone="hold",
            unit=("mark", "marks"),
            oldest=lambda r: "marked_at",
            oldest_label="First marked",
        ),
        Row(
            key="approve-documents",
            label="Document versions for me to approve",
            area="documents",
            module="documents",
            audience=_approver,
            route="documents:list",
            params=lambda r: {"show": "approve"},
            query=_documents,
            definition=lambda r: (
                "Versions in review of the document types you may approve. Each document has "
                "at most one version in review."
            ),
            icon="file-earmark-text",
            tone="progress",
            unit=("version", "versions"),
            oldest=_submitted_at,
            oldest_label="First submitted",
        ),
        Row(
            key="my-audits",
            label="My audits still open",
            area="internal_audits",
            module="internal_audits",
            audience=_quality_duties,
            route="internal_audits:list",
            params=lambda r: {"show": "mine"},
            query=lambda r: audits.audit_list_query(r.user, r.today),
            definition=lambda r: (
                "Audits that have not closed and name you as an auditor or as the manager of "
                "what is audited."
            ),
            icon="journal-text",
            tone="info",
            unit=("audit", "audits"),
            oldest=lambda r: "created_at",
            oldest_label="First planned",
        ),
    )
    deadlines = (
        Row(
            key="overdue-actions",
            label="Overdue corrective actions",
            area="nonconformance",
            module="nonconformance",
            audience=_quality_duties,
            route="nonconformance:action-list",
            params=lambda r: {"show": "overdue"},
            query=lambda r: views.action_list_query(r.user, r.today),
            definition=lambda r: "Open actions on nonconformances whose due date has passed.",
            icon="tools",
            tone="danger",
            unit=("action", "actions"),
            oldest=lambda r: "due_on",
            oldest_label="Earliest due",
            past_due=True,
        ),
        Row(
            key="overdue-capa",
            label="Overdue CAPA actions",
            area="nonconformance",
            module="nonconformance",
            audience=_quality_duties,
            route="nonconformance:capa-action-list",
            params=lambda r: {"show": "overdue"},
            query=actions,
            definition=lambda r: "Open CAPA actions whose current due date has passed.",
            icon="check2",
            tone="danger",
            unit=("action", "actions"),
            oldest=lambda r: "due_on",
            oldest_label="Earliest due",
            past_due=True,
        ),
        Row(
            key="overdue-findings",
            label="Overdue finding responses",
            area="internal_audits",
            module="internal_audits",
            audience=_quality_duties,
            route="internal_audits:finding-list",
            params=lambda r: {"show": "overdue"},
            query=lambda r: audits.finding_list_query(r.user, r.today),
            definition=lambda r: "Open findings across all audits whose response date has passed.",
            icon="journal-text",
            tone="danger",
            unit=("finding", "findings"),
            oldest=lambda r: "respond_by",
            oldest_label="Earliest response date",
            past_due=True,
        ),
        Row(
            key="overdue-reviews",
            label="Overdue document reviews",
            area="documents",
            module="documents",
            audience=_quality_duties,
            route="documents:list",
            params=lambda r: {"show": "overdue"},
            query=_documents,
            definition=lambda r: (
                "Documents in effect whose review date has passed. Retiring documents and "
                "those already marked Revision needed are excluded."
            ),
            icon="file-earmark-text",
            tone="danger",
            unit=("review", "reviews"),
            oldest=lambda r: "next_review",
            oldest_label="Earliest due",
            past_due=True,
        ),
        Row(
            key="upcoming-reviews",
            label=f"Document reviews due within {REVIEW_DUE_DAYS} days",
            area="documents",
            module="documents",
            audience=_quality_duties,
            route="documents:list",
            params=lambda r: {"show": "upcoming"},
            query=_documents,
            definition=lambda r: (
                f"Reviews due from today through {REVIEW_DUE_DAYS} days from today, excluding "
                "retiring documents and those marked Revision needed."
            ),
            icon="clock-history",
            tone="warning",
            unit=("review", "reviews"),
            oldest=lambda r: "next_review",
            oldest_label="Earliest due",
        ),
        Row(
            key="overdue-software-reviews",
            label="Overdue software reviews",
            area="labeval",
            module="labeval",
            audience=_software_duties,
            route="labeval:review-list",
            params=lambda r: {"due": "overdue"},
            query=software_reviews,
            definition=lambda r: (
                "Periodic reviews of active software across the laboratory whose due date "
                "has passed."
            ),
            icon="clock-history",
            tone="danger",
            unit=("review", "reviews"),
            oldest=lambda r: "due_on",
            oldest_label="Earliest due",
            past_due=True,
        ),
    )
    return Dashboard(
        key="quality-work",
        title="Quality work",
        audience=_audience,
        sections=(
            Section("work", "Decisions and open audits", decisions),
            Section("risk", "Overdue and due soon", deadlines),
        ),
        details=details,
        template="core/quality_work.html",
    )
