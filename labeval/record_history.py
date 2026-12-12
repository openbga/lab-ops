"""Field-level history for the software register and risk scale."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.urls import reverse

from accounts.models import User
from core import history
from core.models import AuditEvent, SignOff

from . import history as reviews
from . import plans, release
from .common import require_reader
from .models import (
    ReleaseDecision,
    Requirement,
    RiskLevel,
    SoftwareSystem,
    SoftwareVersion,
    ValidationPlan,
)

SYSTEM_ACTIONS = (
    "registered",
    "owner_changed",
    "version_added",
    "version_withdrawn",
    "plan_started",
    "plan_edited",
    "plan_approved",
    "requirement_added",
    "requirement_edited",
    "requirement_removed",
    "test_added",
    "run_recorded",
    "run_corrected",
    "exception_added",
    "exception_resolved",
    "readiness_added",
    "readiness_answered",
    "release_signed",
    "change_recorded",
    "no_validation_needed",
    "change_validation_started",
    "nonconformance_linked",
    "nonconformance_unlinked",
    "review_interval_changed",
    "system_retired",
    "review_signed",
)


def _require_current_reader(actor):
    current = User.objects.filter(pk=getattr(actor, "pk", None)).first()
    if current is None:
        raise PermissionDenied
    require_reader(current)


def _system(actor, pk):
    _require_current_reader(actor)
    system = get_object_or_404(history.locked(SoftwareSystem.objects.all()), pk=pk)
    return history.Subject(system, system.name, reverse("labeval:system-detail", args=[pk]))


def _risk(actor, pk):
    _require_current_reader(actor)
    level = get_object_or_404(history.locked(RiskLevel.objects.all()), pk=pk)
    return history.Subject(level, level.name, reverse("labeval:risk-list"))


def _events(record, actions):
    return AuditEvent.objects.filter(
        object_type=record._meta.label_lower,
        object_id=str(record.pk),
        action__in=[f"labeval.{action}" for action in actions],
    )


def _system_events(system):
    return _events(system, SYSTEM_ACTIONS)


def _risk_events(level):
    return _events(level, ("risk_added", "risk_retired"))


def _signatures(system):
    releases = ReleaseDecision.objects.filter(version__system=system).order_by()
    return SignOff.objects.filter(
        Q(
            pk__in=ValidationPlan.objects.filter(version__system=system)
            .order_by()
            .values("sign_off_id")
        )
        | Q(pk__in=releases.values("owner_sign_off_id"))
        | Q(pk__in=releases.values("quality_sign_off_id"))
        | Q(pk__in=system.reviews.order_by().values("sign_off_id"))
    )


def _signature_intact(system, signature):
    """Check that a checksum represents the matching domain record or proposal."""
    if signature.record_type == plans.SIGNED_RECORD:
        plan = ValidationPlan.objects.filter(
            pk=signature.record_id, version__system=system, sign_off=signature
        ).first()
        return bool(plan and plans.approval_holds(plans.plans_for(plan.version).get(pk=plan.pk)))
    if signature.record_type == release.RECORD_TYPE:
        decision = (
            ReleaseDecision.objects.filter(
                Q(owner_sign_off=signature) | Q(quality_sign_off=signature),
                version_id=signature.record_id,
                version__system=system,
            )
            .select_related("owner_sign_off", "quality_sign_off")
            .first()
        )
        return bool(decision and release.decision_holds(decision))
    if signature.record_type == reviews.REVIEW_RECORD:
        review = system.reviews.filter(sign_off=signature).select_related("sign_off").first()
        if review:
            try:
                reviews.signed_review(review)
            except ValidationError:
                return False
            return True
    return False


def _owner(system):
    # Keep the name recorded at the assignment, even if the account is renamed later.
    assignment = (
        _events(system, ("registered", "owner_changed"))
        .filter(after__owner_id=system.owner_id)
        .order_by("-occurred_at", "-pk")
        .first()
    )
    account = f"Account {system.owner_id}"
    if assignment and isinstance(name := assignment.after.get("owner"), str) and name:
        return f"{name} · {account}"
    return account


def _put(fields, prefix, values):
    fields.update({f"{prefix} · {label}": value for label, value in values.items()})


def _version_fields(fields, version):
    _put(
        fields,
        f"Version {version.pk}",
        {
            "Version label": version.label,
            "Supplier": version.supplier,
            "Intended use": version.intended_use,
            "Configuration": version.configuration,
            "Connected systems": version.connections,
            "Risk level": version.risk_level.name,
            "Reason for risk level": version.risk_reason,
            "What changed": version.changes,
            "Previous version": version.previous_id,
            "Status": version.get_status_display(),
            "Approved from": version.approved_on,
            "Retired on": version.retired_on,
            "Limits on use": version.limits,
        },
    )
    for plan in version.plans.all():
        _plan_fields(fields, plan)
    for issue in version.exceptions.all():
        _exception_fields(fields, issue)
    for item in version.readiness.all():
        answer = next(iter(item.answers.all()), None)
        _put(
            fields,
            f"Readiness item {item.pk}",
            {
                "Version": version.pk,
                "Question": item.question,
                "Answer": answer.note if answer else None,
                "Answer entry": answer.pk if answer else None,
                "Reason for correction": answer.reason if answer else None,
            },
        )
    for decision in version.decisions.all():
        _put(
            fields,
            f"Release decision {decision.pk}",
            {
                "Version": version.pk,
                "Decision": decision.get_outcome_display(),
                "Reason for the decision": decision.reason,
                "Limits on use": decision.limits,
                "System owner signed": bool(decision.owner_sign_off_id),
                "Quality signed": bool(decision.quality_sign_off_id),
            },
        )


def _plan_fields(fields, plan):
    _put(
        fields,
        f"Plan {plan.pk}",
        {
            "Version": plan.version_id,
            "Revision": plan.number,
            "Copied from plan": plan.source_id,
            "Testing approach": plan.approach,
            "Reason": plan.reason,
            "Approved": plan.is_approved,
        },
    )
    for item in plan.requirements.all():
        _put(
            fields,
            f"Requirement {item.pk}",
            {
                "Plan": plan.pk,
                "Copied from requirement": item.source_id,
                "Description": item.description,
                "Risk level": item.risk_level.name,
                "How to check it": item.get_method_display(),
                "Reason or test notes": item.rationale,
                "Evidence file": item.evidence_id,
                "Evidence checksum (SHA-256)": item.evidence.sha256 if item.evidence_id else None,
            },
        )
    for test in plan.tests.all():
        _test_fields(fields, test)


def _test_fields(fields, test):
    _put(
        fields,
        f"Test {test.pk}",
        {
            "Plan": test.plan_id,
            "Test name": test.title,
            "Test type": test.get_kind_display(),
            "Steps": test.steps,
            "Expected results": test.expected,
            "What you examine": test.scope,
            "Requirements": ", ".join(str(item.pk) for item in test.requirements.all()),
            "Copied from test": test.source_id,
        },
    )
    for run in test.runs.all():
        _put(
            fields,
            f"Run {run.pk}",
            {
                "Test": test.pk,
                "Actual result": run.actual,
                "Outcome": run.outcome,
                "Corrects run": run.corrects_id,
                "Reason for correction": run.reason,
            },
        )
        # Keep immutable identifiers and checksums without copying file names or bytes.
        for evidence in run.evidence.all():
            fields[f"Run {run.pk} · Evidence file {evidence.pk} checksum (SHA-256)"] = (
                evidence.sha256
            )


def _exception_fields(fields, issue):
    result = getattr(issue, "resolution", None)
    prefix = f"Exception {issue.pk}"
    _put(
        fields,
        prefix,
        {
            "Version": issue.version_id,
            "Failed run": issue.failure_id,
            "What happened": issue.happened,
            "Effect on use": issue.effect,
        },
    )
    if result:
        _put(
            fields,
            prefix,
            {
                "Resolution": result.get_outcome_display(),
                "Correction": result.correction,
                "Passing retest": result.retest_id,
                "Retest notes": result.retest_note,
                "Reason for acceptance": result.reason,
                "Limits on use": result.limits,
            },
        )


def _system_fields(system):
    fields = {
        "System name": system.name,
        "Owner": _owner(system),
        "Review interval (months)": system.review_months,
        "Retired on": system.retired_on,
        "Retirement reason": system.retirement_reason,
        "Records location": system.records_location,
    }
    for version in system.versions.select_related("risk_level").prefetch_related(
        "plans__requirements__risk_level",
        "plans__requirements__evidence",
        "plans__tests__requirements",
        "plans__tests__runs__evidence",
        "exceptions__resolution",
        "readiness__answers",
        "decisions",
    ):
        _version_fields(fields, version)
    for notice in system.notices.select_related("decision"):
        decision = getattr(notice, "decision", None)
        _put(
            fields,
            f"Change notice {notice.pk}",
            {
                "What is changing": notice.changes,
                "Effect on use": notice.effect,
                "Supplier applied the release": notice.supplier_release,
                "Decision": (
                    "Awaiting decision"
                    if decision is None
                    else "Validation started"
                    if decision.version_id
                    else "No validation needed"
                ),
                "New version": decision.version_id if decision else None,
                "Reason for the decision": decision.reason if decision else None,
            },
        )
    # Lab eVal already shows saved link identifiers and notes with their own links disabled
    # when nonconformance is off. Do not include fields from the linked record itself.
    for link in system.links.select_related("removal"):
        removal = getattr(link, "removal", None)
        _put(
            fields,
            f"Linked record {link.pk}",
            {
                "Nonconformance number": link.number,
                "Connection to the system": link.note,
                "Status": "Removed" if removal else "Linked",
                "Reason for removal": removal.reason if removal else None,
            },
        )
    for review in system.reviews.select_related("sign_off"):
        fields[f"Review {review.pk} · Signed on"] = review.signed_on
        try:
            facts = reviews.signed_review(review)
        except ValidationError:
            continue
        if isinstance(conclusion := facts.get("conclusion"), str):
            fields[f"Review {review.pk} · Conclusion"] = conclusion
    return fields


def _risk_fields(level):
    return {
        "Name": level.name,
        "Rank": level.rank,
        "Description": level.description,
        "Status": "Active" if level.is_active else "Retired",
    }


def _legacy_system(actor, system, event):
    # Earlier rows may only have references or results. Show values the event recorded,
    # never infer prior values from the current state or render raw JSON.
    action, before, after = event.action, event.before, event.after
    labels = {
        "labeval.registered": {"name": "System name", "owner": "Owner"},
        "labeval.owner_changed": {"owner": "Owner"},
        "labeval.review_interval_changed": {"review_months": "Review interval (months)"},
        "labeval.system_retired": {
            "retired_on": "Retired on",
            "records_location": "Records location",
        },
    }.get(action, {})
    old, new = _recorded(labels, before), _recorded(labels, after)
    if action in {"labeval.registered", "labeval.version_added", "labeval.version_withdrawn"}:
        if type(version := after.get("version_id")) is int:
            fields = {
                "label": "Version label",
                "supplier": "Supplier",
                "intended_use": "Intended use",
                "configuration": "Configuration",
                "connections": "Connected systems",
                "risk_level": "Risk level",
                "risk_reason": "Reason for risk level",
                "changes": "What changed",
                "previous_id": "Previous version",
                "status": "Status",
                "retired_on": "Retired on",
            }
            for source, target in ((before, old), (after, new)):
                values = _recorded(fields, source)
                if isinstance(status := values.get("Status"), str):
                    values["Status"] = dict(SoftwareVersion.Status.choices).get(status, status)
                _put(target, f"Version {version}", values)
    elif action in {"labeval.plan_started", "labeval.plan_edited"}:
        if type(plan := after.get("plan_id")) is int:
            for source, target in ((before, old), (after, new)):
                _put(target, f"Plan {plan}", _recorded({"approach": "Testing approach"}, source))
    elif action in {
        "labeval.requirement_added",
        "labeval.requirement_edited",
        "labeval.requirement_removed",
    }:
        for source, target in ((before, old), (after, new)):
            _legacy_requirement(source.get("requirement"), target)
    elif action == "labeval.readiness_answered" and type(item := after.get("item")) is int:
        for source, target in ((before, old), (after, new)):
            values = _recorded({"note": "Answer", "answer": "Answer entry"}, source)
            _put(target, f"Readiness item {item}", values)
    return old, new


def _legacy_requirement(data, fields):
    if not isinstance(data, dict) or type(item := data.get("id")) is not int:
        return
    values = _recorded(
        {
            "description": "Description",
            "risk_level": "Risk level",
            "method": "How to check it",
            "rationale": "Reason or test notes",
        },
        data,
    )
    if isinstance(method := values.get("How to check it"), str):
        values["How to check it"] = dict(Requirement.Method.choices).get(method, method)
    if isinstance(evidence := data.get("evidence"), dict):
        values.update(
            _recorded({"id": "Evidence file", "sha256": "Evidence checksum (SHA-256)"}, evidence)
        )
    _put(fields, f"Requirement {item}", values)


def _legacy_risk(actor, level, event):
    def values(data):
        fields = _recorded({"name": "Name", "rank": "Rank", "description": "Description"}, data)
        if type(active := data.get("is_active")) is bool:
            fields["Status"] = "Active" if active else "Retired"
        return fields

    return values(event.before), values(event.after)


def _recorded(labels, data):
    return {
        label: data[key]
        for key, label in labels.items()
        if key in data and (data[key] is None or type(data[key]) in (bool, int, str))
    }


def _legacy_reason(actor, record, event):
    return event.reason


ADAPTERS = {
    "eval": history.Adapter(
        "Software system",
        _system,
        _system_fields,
        _system_events,
        signatures=_signatures,
        signature_intact=_signature_intact,
        legacy_fields=_legacy_system,
        legacy_reason=_legacy_reason,
    ),
    "eval-risk": history.Adapter(
        "Software risk level",
        _risk,
        _risk_fields,
        _risk_events,
        legacy_fields=_legacy_risk,
        legacy_reason=_legacy_reason,
    ),
}
