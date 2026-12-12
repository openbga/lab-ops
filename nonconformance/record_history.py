"""History of nonconformances, CAPAs (including their actions), lists and trends.

Links use stable row IDs. File names, file descriptions, bytes, external identifiers,
ticket details and the original membership and size of ticket trends stay out of the index.
A link's visibility, including its reason, follows the reader's current access.
"""

from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.urls import reverse

from accounts.roles import require_staff
from client_notices.models import notice_number
from core.history import Adapter, Subject, locked
from core.models import AuditEvent, SignOff
from core.modules import is_enabled, require_enabled
from desk.selectors import staff_requests
from equipment import selectors as equipment_access

from . import capa_selectors, services, signing, trends
from . import models as m


def _authorize(model, route, title=None):
    def read(actor, pk):
        require_staff(actor)
        require_enabled(services.MODULE)
        row = get_object_or_404(locked(model.objects.all()), pk=pk)
        current = services._current_actor(actor)
        if model is m.Trend:
            get_object_or_404(trends.staff_trends(current), pk=pk)
        elif model is m.Nonconformance:
            row.equipment_visible = is_enabled("equipment") and equipment_access.can_read(current)
            row.readable_tickets = set(
                row.ticket_links.filter(request__in=staff_requests(current)).values_list(
                    "request_id", flat=True
                )
            )
        elif model is m.Capa:
            row.readable_trends = set(
                trends.staff_trends(current).filter(capa=row).values_list("pk", flat=True)
            )
        label = row.name if model is m.TrendRule else title or row.number
        return Subject(row, label, reverse(f"nonconformance:{route}", args=() if title else (pk,)))

    return read


def _events(record):
    own = Q(object_type=record._meta.label_lower, object_id=str(record.pk))
    if isinstance(record, (m.Nonconformance, m.Capa)):
        own |= Q(
            object_type=record.actions.model._meta.label_lower,
            object_id__in=[str(pk) for pk in record.actions.values_list("pk", flat=True)],
        )
    return AuditEvent.objects.filter(own).filter(
        Q(action__startswith="nonconformance.")
        | Q(action__startswith="corrective_action.")
        | Q(action__startswith="capa.")
        | Q(action__startswith="capa_action.")
        | Q(action__startswith="trend.")
        | Q(action__startswith="trend_rule.")
    )


def _signatures(record):
    own = Q(record_type=record._meta.label_lower, record_id=record.pk)
    if isinstance(record, m.Capa):
        own |= Q(
            record_type=m.CapaAction._meta.label_lower, record_id__in=record.actions.values("pk")
        )
    return SignOff.objects.filter(own)


def _intact(record, sign_off):
    if not hasattr(record, "history_signatures"):
        record.history_signatures = {row.sign_off_id: row for row in record.closings.all()}
        if isinstance(record, m.Capa):
            for row in record.plan_approvals.all():
                record.history_signatures[row.sign_off_id] = row
            for row in record.signed_decisions.select_related("action"):
                record.history_signatures[row.sign_off_id] = row
    row = record.history_signatures.get(sign_off.pk)
    if isinstance(row, m.PlanApproval):
        return capa_selectors.approval_holds(row, sign_off, record)
    if isinstance(row, m.CapaDecisionSignature):
        row.sign_off = sign_off
        return signing.decision_holds(row)
    if row is None:
        return False
    key = "capa" if isinstance(record, m.Capa) else "nonconformance"
    return signing.closing_holds(row, sign_off, record._meta.label_lower, record.pk, key)


def _visible_event(actor, record, event):
    values = event.after or event.before or {}
    if event.action in ("nonconformance.ticket_linked", "nonconformance.ticket_unlinked"):
        return values.get("request_id") in record.readable_tickets
    if event.action in services.EQUIPMENT_EVENTS:
        return record.equipment_visible
    if event.action == "capa.trend_linked":
        return values.get("trend_id") in record.readable_trends
    return True


def _project(actor, record, fields):
    for key, value in list(fields.items()):
        if key.endswith(" · Scan status"):
            # The immutable field predates scanning. Keep the stored revision unchanged.
            fields[f"{key} at upload"] = fields.pop(key)
        elif key.startswith("Ticket link ") and int(value) not in record.readable_tickets:
            del fields[key]
        elif key.startswith("Equipment link ") and not record.equipment_visible:
            del fields[key]
        elif key.startswith("Linked trend ") and int(value) not in record.readable_trends:
            del fields[key]
    return fields


# Allowlisted model fields, shared by the current reading and sparse legacy events.
_RECORD = """number title laboratory owner raised_by raised_at status root_cause effectiveness
    effectiveness_note effectiveness_checked_at effectiveness_checked_by closed_at closed_by
    closure_note""".split()
_ACTION = "description created_by created_at due_on finished_by finished_at finish_note".split()
_REMOVAL = "removed_by removed_at removal_reason".split()
_LINK = ["added_by", "added_at", *_REMOVAL]
_FILE = """size content_type sha256 scan_status added_by added_at withdrawn_by withdrawn_at
    withdrawal_reason""".split()
_DECISION = "decision decision_note decided_by decided_at".split()
_FIELDS = {
    m.Nonconformance: _RECORD
    + """description source severity area containment similar_cases
        impact impact_assessment impact_recorded_by impact_recorded_at client_notice client_told_on
        client_told_how client_told_by notice_evidence""".split(),
    m.Capa: _RECORD
    + """problem origin extent risk_level risk_reasoning root_cause_method
        plan_changed approved_revision check_plan check_from""".split(),
    m.CorrectiveAction: _ACTION + ["assignee", "status"],
    m.CapaAction: _ACTION
    + _REMOVAL
    + """kind owner done_when state approved_in verified_by
        verified_at verification_note returned_by returned_at return_reason returned_finish_note
        removed_after""".split(),
    m.CapaLink: _LINK + ["nonconformance", "capa"],
    m.Relation: _LINK + ["earlier", "later", "kind"],
    m.EquipmentLink: _LINK + ["asset"],
    m.ExternalLink: _LINK + ["link", "role"],
    m.CapaEvidenceLink: _LINK + ["link"],
    m.RecordFile: _FILE,
    m.CapaEvidenceFile: _FILE,
    m.CapaActionExtension: """due_on_before new_due_on reason asked_by asked_at state decided_by
        decided_at decision_note""".split(),
    m.NonconformanceCapaDecision: ["decision", "note", "decided_by", "decided_at"],
    m.CapaCheck: "plan_revision planned planned_from result note checked_by checked_at".split(),
    m.RecurrenceWatch: "period_days started_at ends_on ends_at zone ended_at ended_by".split(),
    m.PossibleRecurrence: _DECISION
    + "watch nonconformance area source marked_at marked_by".split(),
    m.CapaSettings: ["risk_levels", "root_cause_methods", "recurrence_watch_days"],
    m.TrendRule: """name ticket_kind sources grouping period_days threshold created_by created_at
        retired_by retired_at retire_reason""".split(),
    m.Trend: _DECISION
    + """number rule rule_revision rule_name sources grouping period_days
        threshold group_source group_area counted_from reached_at raised_by capa""".split(),
}


def _values(model, data, prefix=""):
    if not isinstance(data, dict):
        return
    for name in _FIELDS[model]:
        if name not in data:
            continue
        field = model._meta.get_field(name)
        value = data[name]
        if name == "notice_evidence":
            # No key for an absent link, preserving existing history fingerprints.
            if value is not None:
                yield prefix + "Client notice number", notice_number(value)
            continue
        if name == "laboratory" and value is None:
            # Whole-organization records predate this field. Keep their original fingerprint.
            continue
        if isinstance(value, list) and name in ("risk_levels", "root_cause_methods", "sources"):
            value = "\n".join(item for item in value if isinstance(item, str))
        if isinstance(value, (dict, list)):
            continue
        if field.choices:
            value = dict(field.flatchoices).get(value, value)
        label = str(field.verbose_name).capitalize()
        if field.is_relation:
            label += " ID"
            if value is not None:
                value = str(value)
        yield prefix + label, value


def _add(fields, row, label=""):
    model = type(row)
    data = {name: getattr(row, model._meta.get_field(name).attname) for name in _FIELDS[model]}
    fields.update(_values(model, data, f"{label} · " if label else ""))


def _fields(record):
    fields = {}
    _add(fields, record)
    if isinstance(record, m.Nonconformance):
        for row in record.ticket_links.filter(removed_at__isnull=True):
            fields[f"Ticket link {row.pk}"] = row.request_id
        for row in record.equipment_links.all():
            _add(fields, row, f"Equipment link {row.pk}")
        for row in record.files.all():
            _add(fields, row, f"File {row.pk}")
        for row in record.external_links.all():
            _add(fields, row, f"External record {row.pk}")
        # Keep the original link distinguishable after removal. The supplied name is
        # unverified, so attribution stays with the connected system's account.
        origin = m.ExternalOrigin.objects.filter(
            nonconformance=record, reference__nonconformance=record
        )
        if reference_id := origin.values_list("reference_id", flat=True).first():
            fields["Original external record ID"] = reference_id
        for row in m.Relation.objects.filter(Q(earlier=record) | Q(later=record)):
            _add(fields, row, f"Relation {row.pk}")
        for row in m.NonconformanceCapaDecision.objects.filter(nonconformance=record):
            _add(fields, row, "CAPA decision")
        for row in record.actions.all():
            _add(fields, row, f"Action {row.pk}")
        links = record.capa_links.all()
        marks = m.PossibleRecurrence.objects.filter(nonconformance=record)
    elif isinstance(record, m.Capa):
        for pk in record.trends.values_list("pk", flat=True):
            fields[f"Linked trend {pk}"] = pk
        for row in record.actions.all():
            _add(fields, row, f"Action {row.pk}")
        for model, label in (
            (m.CapaActionExtension, "extension"),
            (m.CapaEvidenceFile, "file"),
            (m.CapaEvidenceLink, "evidence record"),
        ):
            for row in model.objects.filter(action__capa=record):
                _add(fields, row, f"Action {row.action_id} · {label} {row.pk}")
        for row in record.checks.all():
            _add(fields, row, f"Check {row.number}")
        for row in record.recurrence_watches.all():
            _add(fields, row, f"Watch {row.pk}")
            for i, pair in enumerate(row.pairs, 1):
                fields[f"Watch {row.pk} · Area {i}"] = pair.get("area")
                fields[f"Watch {row.pk} · Source {i}"] = pair.get("source")
        links = record.nonconformance_links.all()
        marks = m.PossibleRecurrence.objects.filter(watch__capa=record)
    else:
        if isinstance(record, m.TrendRule):
            fields["Categories"] = "\n".join(item["label"] for item in record.categories)
        elif isinstance(record, m.Trend) and not record.counts_tickets:
            fields["Count"] = record.count
            fields["Nonconformances"] = ", ".join(
                trends.counted_records(record).values_list("number", flat=True)
            )
        return fields
    for row in links:
        _add(fields, row, f"CAPA link {row.pk}")
    for row in marks.select_related("watch"):
        _add(fields, row, f"Possible recurrence {row.pk}")
        fields[f"Possible recurrence {row.pk} · CAPA ID"] = row.watch.capa_id
    return fields


def _legacy(actor, record, event):
    model = type(record)
    prefix = ""
    if event.object_type != model._meta.label_lower:
        model = record.actions.model
        prefix = f"Action {event.object_id} · "
    return tuple(dict(_values(model, values, prefix)) for values in (event.before, event.after))


def _reason(actor, record, event):
    return event.reason


def _adapter(label, model, route, *, signed=False, title=None):
    return Adapter(
        label,
        _authorize(model, route, title),
        _fields,
        _events,
        signatures=_signatures if signed else None,
        signature_intact=_intact if signed else None,
        project=_project if signed else None,
        visible_event=_visible_event if signed else None,
        legacy_fields=_legacy,
        legacy_reason=_reason,
    )


ADAPTERS = {
    "nc": _adapter("Nonconformance", m.Nonconformance, "detail", signed=True),
    "capa": _adapter("CAPA", m.Capa, "capa-detail", signed=True),
    "capa-settings": _adapter("CAPA lists", m.CapaSettings, "capa-settings", title="CAPA lists"),
    "trend-rule": _adapter("Trend rule", m.TrendRule, "trend-rules", title="Trend rules"),
    "trend": _adapter("Trend", m.Trend, "trend-detail"),
}
