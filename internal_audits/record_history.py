"""Field history for the three records changed by the internal audits services.

An audit owns all its checklist, evidence and finding events. A ticket examined
on it is visible only to its current readers, even after removal. History omits
external identifiers, examined notes, file names, descriptions and contents.
"""

from django.shortcuts import get_object_or_404
from django.urls import reverse

from core import history
from core.models import SignOff

from . import programme_services, selectors, services
from .models import AuditSettings, ExaminedKind, FindingLink


def _audit(actor, pk):
    audit = get_object_or_404(history.locked(selectors.staff_audits(actor)), pk=pk)
    services._current_actor(actor)
    return history.Subject(audit, str(audit), reverse("internal_audits:detail", args=[pk]))


def _programme(actor, pk):
    programme = get_object_or_404(history.locked(selectors.staff_programmes(actor)), pk=pk)
    services._current_actor(actor)
    return history.Subject(
        programme, str(programme), reverse("internal_audits:programme-detail", args=[pk])
    )


def _settings(actor, pk):
    selectors.staff_audits(actor)
    row = get_object_or_404(history.locked(AuditSettings.objects.all()), pk=pk, revision__gt=0)
    services._current_actor(actor)
    return history.Subject(row, "Finding classes", reverse("internal_audits:classes"))


def _group(fields, label, values):
    fields.update({f"{label} · {field}": value for field, value in values.items()})


def _audit_fields(audit):
    fields = {
        "Audit number": audit.number,
        "Title": audit.title,
        "Areas audited": audit.areas,
        "Processes audited": audit.processes,
        "Requirements and documents audited": audit.requirements,
        "Audit criteria": audit.criteria,
        "Planned from": audit.planned_from,
        "Planned to": audit.planned_to,
        "Team responsible ID": audit.team_id,
        "Manager ID": audit.manager_id,
        "Status": audit.get_status_display(),
        "Started": audit.started_at,
        "Started by ID": audit.started_by_id,
        "Summary and conclusions": audit.summary,
        "Reported": audit.reported_at,
        "Acknowledged": audit.acknowledged_at,
        "Closed": audit.closed_at,
    }
    # Preserve the original field fingerprint for existing organization-wide records.
    if audit.laboratory_id is not None:
        fields["Performing laboratory ID"] = audit.laboratory_id
    for row in audit.auditors.all():
        _group(
            fields,
            f"Auditor assignment {row.pk}",
            {
                "Staff ID": row.user_id,
                "Lead auditor": row.is_lead,
                "Stated independence": row.stated_at,
                "Member of team responsible": row.stated_in_team,
                "Justification": row.statement_reason,
                "Removed": row.removed_at,
            },
        )
    for row in audit.coverage.select_related("item__programme"):
        _group(
            fields,
            f"Programme link {row.pk}",
            {
                "Item": f"{row.item.programme.number} item {row.item.number}",
                "Removed": row.removed_at,
            },
        )
    for row in audit.questions.all():
        _group(
            fields,
            f"Question {row.number}",
            {
                "Question": row.text,
                "Requirement or clause": row.reference,
                "Answer": row.get_answer_display(),
                "Note": row.note,
                "Answered": row.answered_at,
                "Answered by ID": row.answered_by_id,
                "Removed": row.removed_at,
            },
        )
    for row in audit.findings.select_related("question"):
        _group(
            fields,
            f"Finding F{row.number}",
            {
                "What was found": row.statement,
                "Checklist question": row.question.number if row.question_id else None,
                "Class": row.finding_class,
                "Needs corrective action": row.needs_action,
                "Requirement": row.requirement,
                "Evidence": row.evidence,
                "Response due": row.respond_by,
                "Withdrawn": row.withdrawn_at,
                "Withdrawal reason": row.withdrawal_reason,
                "Closed": row.closed_at,
                "What was carried out and how it was checked": row.closure_note,
            },
        )
    links = FindingLink.objects.filter(finding__audit=audit).select_related(
        "finding", "nonconformance", "capa"
    )
    for row in links:
        _group(
            fields,
            f"Finding F{row.finding.number} link {row.pk}",
            {
                "Record": (row.nonconformance or row.capa).number,
                "Opened from finding": row.opened_from_finding,
                "Removed": row.removed_at,
                "Removal reason": row.removal_reason,
            },
        )
    # The same allowlist as the domain events. Do not copy an examined note,
    # an external record's identifier, a file name, a description or bytes.
    for row in audit.examined.select_related("nonconformance", "capa", "document", "link"):
        label = f"Examined record {row.pk}"
        values = {"Kind": row.get_kind_display(), "Removed": row.removed_at}
        if row.kind == ExaminedKind.TICKET:
            label = f"Examined ticket {row.pk}"
            values["Ticket ID"] = row.request_id
        elif row.kind == ExaminedKind.RECORD:
            values["Record type"] = services.examined_code(row)
            values["Link ID"] = str(row.link_id)
        else:
            values["Number"] = services.examined_code(row)
            if row.kind == ExaminedKind.DOCUMENT:
                values["Version ID"] = row.version_id
        _group(fields, label, values)
    for row in audit.files.all():
        _group(
            fields,
            f"File {row.pk}",
            {
                "Size in bytes": row.size,
                "Content type": row.content_type,
                "SHA-256": row.sha256,
                "Withdrawn": row.withdrawn_at,
                "Withdrawal reason": row.withdrawal_reason,
            },
        )
    return fields


def _tickets(actor, audit):
    # Cache only on this reading's fresh audit. Use the same permission decision
    # for every revision, the current record and the reasons on the events.
    if not hasattr(audit, "_history_tickets"):
        rows = selectors.examined_rows(services._current_actor(actor), audit)
        audit._history_tickets = {
            f"Examined ticket {pk}": (request_id, number)
            for pk, request_id, number in rows.filter(kind=ExaminedKind.TICKET).values_list(
                "pk", "request_id", "request__number"
            )
        }
    return audit._history_tickets


def _project_audit(actor, audit, fields):
    for key in list(fields):
        if not key.startswith("Examined ticket "):
            continue
        label, _, field = key.partition(" · ")
        ticket = _tickets(actor, audit).get(label)
        if ticket is None:
            del fields[key]
        elif field == "Ticket ID":
            del fields[key]
            fields[f"{label} · Number"] = ticket[1]
    return fields


def _visible(actor, audit, event):
    if event.action not in ("internal_audit.examined_added", "internal_audit.examined_removed"):
        return True
    data = event.after or event.before or {}
    if not isinstance(data, dict):
        return False
    if data.get("kind") != ExaminedKind.TICKET:
        return data.get("kind") in ExaminedKind.values and "request_id" not in data
    ticket = _tickets(actor, audit).get(f"Examined ticket {data.get('examined_id')}")
    return ticket is not None and ticket[0] == data.get("request_id")


def _programme_fields(programme):
    fields = {
        "Programme number": programme.number,
        "Title": programme.title,
        "Period from": programme.period_from,
        "Period to": programme.period_to,
        "Methods, responsibilities and reporting": programme.approach,
        "Status": programme.get_status_display(),
        "Approved revision": programme.approved_revision,
    }
    for row in programme.items.all():
        if row.laboratory_id is not None:
            fields[f"Item {row.number} · Performing laboratory ID"] = row.laboratory_id
        _group(
            fields,
            f"Item {row.number}",
            {
                "Area": row.area,
                "Processes": row.processes,
                "Requirements and documents": row.requirements,
                "Audits in the period": row.audits_due,
                "Factors": ", ".join(
                    programme_services.FACTOR_LABELS[value] for value in row.factors
                ),
                "Reason for the frequency": row.reason,
                "First approved in": row.approved_in,
                "Removed": row.removed_at,
                "Removal reason": row.removal_reason,
            },
        )
    return fields


def _settings_fields(row):
    return {
        "Classes that need corrective action": "\n".join(row.action_classes),
        "Classes that need none": "\n".join(row.other_classes),
    }


def _signatures(record):
    return SignOff.objects.filter(record_type=record._meta.label_lower, record_id=record.pk)


def _audit_intact(audit, signature):
    return services.signature_matches(
        audit, signature, acknowledgement=signature.pk == audit.acknowledgement_sign_off_id
    )


def _programme_intact(programme, signature):
    if not hasattr(programme, "_history_approvals"):
        programme._history_approvals = {row.sign_off_id: row for row in programme.approvals.all()}
    approval = programme._history_approvals.get(signature.pk)
    return (
        approval is not None
        and programme_services.signed_approval(approval, signature, programme) is not None
    )


# Older events describe individual changes, not complete revisions. Use their
# recorded values only. In particular, never substitute today's answers or text.
_LEGACY = {
    "title": "Title",
    "areas": "Areas audited",
    "processes": "Processes",
    "requirements": "Requirements and documents",
    "criteria": "Audit criteria",
    "planned_from": "Planned from",
    "planned_to": "Planned to",
    "team_id": "Team responsible ID",
    "laboratory_id": "Performing laboratory ID",
    "manager_id": "Manager ID",
    "lead_id": "Lead auditor ID",
    "status": "Status",
    "summary": "Summary and conclusions",
    "user_id": "Staff ID",
    "in_team": "Member of team responsible",
    "question_id": "Question ID",
    "text": "Question",
    "reference": "Requirement or clause",
    "answer": "Answer",
    "note": "Note",
    "finding_id": "Finding ID",
    "statement": "What was found",
    "finding_class": "Class",
    "needs_action": "Needs corrective action",
    "requirement": "Requirement",
    "evidence": "Evidence",
    "respond_by": "Response due",
    "number": "Number",
    "period_from": "Period from",
    "period_to": "Period to",
    "approach": "Methods, responsibilities and reporting",
    "approved_revision": "Approved revision",
    "area": "Area",
    "audits_due": "Audits in the period",
    "reason": "Reason for the frequency",
}
_LEGACY_FILE = {
    "file_id": "File ID",
    "sha256": "SHA-256",
    "size": "Size in bytes",
    "content_type": "Content type",
    "withdrawn": "Withdrawn",
}
_LEGACY_EXAMINED = {
    "kind": "Kind",
    "number": "Number",
    "version_id": "Version ID",
    "record_type": "Record type",
}


def _legacy(actor, record, event):
    labels = _LEGACY
    if event.action.startswith("internal_audit.examined_"):
        labels = _LEGACY_EXAMINED
    elif event.action.startswith("internal_audit.file_"):
        labels = _LEGACY_FILE

    def values(data):
        if not isinstance(data, dict):
            return {}
        result = {
            label: data[key]
            for key, label in labels.items()
            if key in data and isinstance(data[key], (str, int))
        }
        if event.action in ("internal_audit.created", "internal_audit.plan_updated"):
            for key, label in (
                ("auditor_ids", "Auditor IDs"),
                ("programme_item_ids", "Programme item IDs"),
            ):
                ids = data.get(key)
                if isinstance(ids, list) and all(type(pk) is int for pk in ids):
                    result[label] = ", ".join(map(str, ids))
        if event.action in ("audit_programme.item_added", "audit_programme.item_updated"):
            factors = data.get("factors")
            if isinstance(factors, list) and all(
                isinstance(factor, str) and factor in programme_services.FACTOR_LABELS
                for factor in factors
            ):
                result["Factors"] = ", ".join(
                    programme_services.FACTOR_LABELS[factor] for factor in factors
                )
        if event.action == "internal_audit.classes_saved":
            for key, title in (
                ("action_classes", "Classes that need corrective action"),
                ("other_classes", "Classes that need none"),
            ):
                names = data.get(key)
                if isinstance(names, list) and all(isinstance(name, str) for name in names):
                    result[title] = "\n".join(names)
        if event.action == "internal_audit.questions_added":
            questions = data.get("questions")
            for question in questions if isinstance(questions, list) else ():
                if isinstance(question, dict) and type(question.get("number")) is int:
                    _group(
                        result,
                        f"Question {question['number']}",
                        {
                            labels[key]: question[key]
                            for key in ("text", "reference")
                            if isinstance(question.get(key), str)
                        },
                    )
        return result

    return values(event.before), values(event.after)


def _legacy_reason(actor, record, event):
    return event.reason


ADAPTERS = {
    "audit": history.Adapter(
        "Internal audit",
        _audit,
        _audit_fields,
        services._events,
        _signatures,
        project=_project_audit,
        visible_event=_visible,
        signature_intact=_audit_intact,
        legacy_fields=_legacy,
        legacy_reason=_legacy_reason,
    ),
    "programme": history.Adapter(
        "Audit programme",
        _programme,
        _programme_fields,
        services._events,
        _signatures,
        signature_intact=_programme_intact,
        legacy_fields=_legacy,
        legacy_reason=_legacy_reason,
    ),
    "audit-settings": history.Adapter(
        "Finding classes",
        _settings,
        _settings_fields,
        services._events,
        legacy_fields=_legacy,
        legacy_reason=_legacy_reason,
    ),
}
