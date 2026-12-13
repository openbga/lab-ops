"""Dated work from quality records, internal audits and the software register.

Use the scope's reading of the module switches and each register's assignment and access rules.
"""

from django.db.models import CharField, Q, Value
from django.db.models.functions import Cast, Concat
from django.urls import reverse

from agreements import selectors as agreements
from checklists import selectors as checklists
from checklists.onboarding import selectors as onboarding
from clients.permissions import MANAGE_ROLES
from equipment import selectors as equipment
from internal_audits import selectors as audits
from internal_audits.models import Audit, AuditStatus, ExternalFinding, Finding
from labeval.history import scheduled_reviews
from management_reviews import selectors as meetings
from nonconformance import capa_selectors, proficiency, risks
from nonconformance.models import (
    ActionStatus,
    Capa,
    CapaAction,
    CapaActionState,
    CapaStatus,
    CorrectiveAction,
    ProficiencyEvent,
    ProficiencyState,
)

from .common import Source, register_number
from .indicators import review_work


def sources(scope):
    if scope.modules.get("nonconformance"):
        yield from _actions(scope)
        yield from _proficiency(scope)
        yield _risks(scope)
        if "supervisor" in scope.roles:
            yield review_work(scope)
    if scope.modules.get("internal_audits"):
        yield from _audits(scope)
        yield _external_findings(scope)
    if scope.modules.get("agreements"):
        if not scope.supervising or scope.roles.intersection(MANAGE_ROLES):
            yield _agreements(scope)
    if scope.modules.get("equipment"):
        if not scope.supervising or equipment.can_manage(scope.user):
            yield from _equipment(scope)
    if scope.modules.get("checklists"):
        if not scope.supervising or checklists.can_manage(scope.user):
            yield _checklists(scope)
        if not scope.supervising or scope.roles.intersection(MANAGE_ROLES):
            yield _onboarding(scope)
    if scope.modules.get("management_reviews"):
        if (not scope.team and not scope.supervising) or meetings.can_manage(scope.user):
            actions = meetings.scoped_actions(scope.user).filter(
                completed_at=None, withdrawn_at=None
            )
            if not scope.supervising:
                actions = actions.filter(owner_id__in=scope.owners)
            yield Source(
                key="management-action",
                label="Management review action",
                rows=actions,
                day="due_on",
                reference=register_number("MRA-", "pk"),
                url=lambda obj, target: reverse("management_reviews:action-detail", args=[target]),
            )
    if scope.modules.get("labeval"):
        reviews = scheduled_reviews()
        if not scope.supervising:
            reviews = reviews.filter(owner_id__in=scope.owners)
        yield Source(
            key="software-review",
            label="Software review",
            rows=reviews,
            day="due_on",
            url=lambda obj, target: reverse("labeval:history", args=[target]),
        )


def _actions(scope):
    corrective = CorrectiveAction.objects.filter(status=ActionStatus.OPEN)
    actions = CapaAction.objects.filter(state__in=capa_selectors.UNFINISHED)
    checks = Capa.objects.filter(status=CapaStatus.EFFECTIVENESS_CHECK, effectiveness="")
    if not scope.supervising:
        corrective = corrective.filter(assignee_id__in=scope.owners)
        actions = actions.filter(owner_id__in=scope.owners)
        checks = checks.filter(owner_id__in=scope.owners)

    yield Source(
        key="corrective-action",
        label="Nonconformance action",
        rows=corrective,
        day="due_on",
        target="nonconformance_id",
        reference="nonconformance__number",
        url=lambda obj, target: (
            reverse("nonconformance:detail", args=[target]) + "#actions-heading"
        ),
    )
    yield Source(
        key="capa-action",
        label="CAPA action",
        rows=actions,
        day="due_on",
        # An action still awaiting plan approval is never overdue.
        late=Q(state=CapaActionState.OPEN, due_on__lt=scope.today),
        target="capa_id",
        reference="capa__number",
        url=lambda obj, target: (
            reverse("nonconformance:capa-detail", args=[target]) + "#plan-heading"
        ),
    )
    yield Source(
        key="capa-check",
        label="CAPA effectiveness check",
        rows=checks,
        day="check_from",
        date_label="Available from",
        late=Value(False),
        reference="number",
        url=lambda obj, target: (
            reverse("nonconformance:capa-detail", args=[target]) + "#effectiveness-heading"
        ),
    )
    if not scope.team and "supervisor" in scope.roles:
        # The requested date does not apply until a supervisor grants the extension.
        yield Source(
            key="capa-extension",
            label="CAPA extension decision",
            rows=capa_selectors.extension_decisions(scope.user),
            day="due_on_before",
            date_label="Current due date",
            target="action__capa_id",
            reference="action__capa__number",
            url=lambda obj, target: reverse(
                "nonconformance:capa-extension-decide", args=[target, obj]
            ),
        )


def _audits(scope):
    records = Audit.objects.all()
    if scope.team:
        records = records.filter(team=scope.team)
    elif not scope.supervising:
        records = audits.mine(records, scope.user)

    yield Source(
        key="planned-audit",
        label="Planned audit",
        rows=records.filter(status=AuditStatus.PLANNED),
        day="planned_from",
        late_day="planned_to",
        date_label="Starts",
        late=Q(planned_to__lt=scope.today),
        reference="number",
        url=lambda obj, target: reverse("internal_audits:detail", args=[target]),
    )
    findings = audits.open_findings(Finding.objects.filter(audit__in=records))
    yield Source(
        key="finding-response",
        label="Finding response",
        rows=findings,
        day="respond_by",
        target="audit_id",
        reference=Concat("audit__number", Value("-F"), Cast("number", CharField())),
        url=lambda obj, target: (
            reverse("internal_audits:detail", args=[target]) + "#findings-heading"
        ),
    )


def _external_findings(scope):
    findings = ExternalFinding.objects.filter(completed_at__isnull=True, withdrawn_at__isnull=True)
    if not scope.supervising:
        findings = findings.filter(owner_id__in=scope.owners)
    return Source(
        key="external-finding",
        label="External finding",
        date_label="Due date",
        rows=findings,
        day="due_on",
        target="assessment_id",
        reference=Concat(
            register_number("EXT-", "assessment_id"),
            Value("-F"),
            Cast("pk", CharField()),
        ),
        url=lambda obj, target: (
            reverse("internal_audits:assessment-detail", args=[target]) + f"#finding-{obj}"
        ),
    )


def _risks(scope):
    rows = risks.scheduled_risks().filter(review_on__isnull=False)
    if not scope.supervising:
        rows = rows.filter(owner_id__in=scope.owners)
    return Source(
        key="risk-review",
        label="Service risk review",
        rows=rows,
        day="review_on",
        # A new review may be scheduled for a date used before.
        identity=Concat(Cast("pk", CharField()), Value("-"), Cast("revision", CharField())),
        reference=register_number("RISK-", "pk"),
        url=lambda obj, target: reverse("nonconformance:risk-detail", args=[target]),
    )


def _proficiency(scope):
    records = ProficiencyEvent.objects.filter(acceptable__isnull=True)
    waiting = records.filter(director_sign_off__isnull=True)
    if not scope.supervising:
        waiting = waiting.filter(
            Q(analyst_sign_off__isnull=True, analyst_id__in=scope.owners)
            | Q(
                analyst_sign_off__isnull=False,
                director_id__in=scope.owners,
                director__in=proficiency.directors(),
            )
        )

    def work(key, label, rows):
        return Source(
            key=key,
            label=label,
            rows=rows,
            day="due_on",
            date_label="Due date",
            reference=register_number("PT-", "pk"),
            url=lambda obj, target: reverse("nonconformance:proficiency-detail", args=[target]),
        )

    yield work("proficiency-sign", "Proficiency attestation", waiting)
    # Evaluation is unassigned work shared by supervisors, never a team assignment.
    if not scope.team and "supervisor" in scope.roles:
        yield work(
            "proficiency-evaluate",
            "Proficiency evaluation",
            proficiency.filter_state(records, ProficiencyState.EVALUATION),
        )


def _checklists(scope):
    runs = checklists.runs(scope.user).filter(sign_off=None, cancelled_at=None)
    if scope.team:
        runs = runs.filter(Q(template__team=scope.team) | Q(template__person_id__in=scope.owners))
    elif not scope.supervising:
        assigned_teams = checklists.teams().filter(memberships__user=scope.user)
        runs = runs.filter(Q(template__person=scope.user) | Q(template__team__in=assigned_teams))
    return Source(
        key="checklist-run",
        label="Checklist run",
        rows=runs,
        day="due_on",
        reference=register_number("RUN-", "pk"),
        url=lambda obj, target: reverse("checklists:detail", args=[target]),
    )


def _onboarding(scope):
    steps = onboarding.steps(scope.user, roles=scope.roles).filter(outcome="", run__closed_at=None)
    if not scope.supervising:
        steps = steps.filter(assignee_id__in=scope.owners)
    return Source(
        key="onboarding-step",
        label="Onboarding step",
        rows=steps,
        day="due_on",
        target="run_id",
        reference=Concat(
            register_number("ONB-", "run_id"),
            Value("-S"),
            Cast("position", CharField()),
        ),
        url=lambda obj, target: reverse("checklists:onboarding-detail", args=[target]),
        reminder_owner="assignee_id",
    )


def _agreements(scope):
    records = agreements.agreements(scope.user, roles=scope.roles).filter(
        client__isnull=False, ended_at=None
    )
    if not scope.supervising:
        records = records.filter(reviewer_id__in=scope.owners)
    return Source(
        key="agreement-review",
        label="Agreement review",
        rows=records,
        day="review_due_on",
        reference=register_number("AGR-", "pk"),
        url=lambda obj, target: reverse("agreements:detail", args=[target]),
        reminder_owner="reviewer_id",
    )


def _equipment(scope):
    assets = equipment.assets(scope.user).filter(retired_at=None)
    if not scope.supervising:
        assets = assets.filter(custodian_id__in=scope.owners)
    for kind in ("calibration", "maintenance"):
        yield Source(
            key=f"equipment-{kind}",
            label=f"Equipment {kind}",
            rows=assets,
            day=f"{kind}_due_on",
            reference=register_number("EQ-", "pk"),
            url=lambda obj, target: reverse("equipment:detail", args=[target]),
        )
