"""External visits have their own register. The assessment lock and revision cover
the visit, findings and links, including corrections made after a finding ends.
"""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404
from django.utils import timezone

from accounts.acting import acting_change, try_hold_access
from accounts.directory import human_accounts
from accounts.models import User
from accounts.roles import ROLES, has_role, require_staff
from core import history
from core.audit import record_event
from core.modules import lock_enabled
from locations import quality

from . import services
from .models import ExternalAssessment

FAMILY = "external-assessment"
LINK_OPENED = "external_assessment.finding_opened"
LINK_REMOVED = "external_assessment.finding_unlinked"
LINK_EVENTS = (LINK_OPENED, LINK_REMOVED)
STALE = "This assessment changed after you opened it. Reload it and review the latest details."


def can_manage(user):
    return has_role(user, *ROLES) and services.can_conduct(user)


def _manager(actor):
    actor = services._current_actor(actor)
    if not can_manage(actor):
        raise PermissionDenied("You need permission to conduct audits to manage assessments.")
    return actor


def lock_assessment(actor, assessment, expected_revision):
    require_staff(actor)
    lock_enabled(services.MODULE)
    assessment = get_object_or_404(
        ExternalAssessment.objects.select_for_update(), pk=getattr(assessment, "pk", assessment)
    )
    actor = _manager(actor)
    if type(expected_revision) is not int or assessment.revision != expected_revision:
        raise ValidationError(STALE)
    history.track(FAMILY, assessment)
    return assessment, actor


def lock_finding(assessment, finding, *, removing=False):
    finding = get_object_or_404(
        assessment.findings.select_for_update(), pk=getattr(finding, "pk", finding)
    )
    if not removing and not finding.is_open:
        raise ValidationError("This finding has already been completed or withdrawn.")
    return finding


def _record_change(actor, assessment, action, *, reason, before=None, after=None):
    """Advance the locked visit only once, also for a change to a child record."""
    reason = services._text(reason, "reason", "A reason", limit=2000)
    actor = _manager(actor)
    assessment.revision += 1
    assessment.save()
    record_event(
        actor=actor, action=action, obj=assessment, before=before, after=after, reason=reason
    )


def _details(kind, body, visited_on, laboratory, current_id=None):
    if kind not in ExternalAssessment.Kind.values:
        raise ValidationError({"kind": "Choose the type of visit."})
    if type(visited_on) is not date or visited_on > services.laboratory_today():
        raise ValidationError({"visited_on": "Enter a visit date of today or earlier."})
    return {
        "kind": kind,
        "body": services._text(body, "body", "The assessing body", limit=160),
        "visited_on": visited_on,
        "laboratory": quality.resolve_laboratory(laboratory, current_id=current_id),
    }


def _visit_payload(assessment):
    return {
        "kind": assessment.kind,
        "body": assessment.body,
        "visited_on": assessment.visited_on.isoformat(),
        "laboratory_id": assessment.laboratory_id,
    }


@acting_change
@history.change
def create_assessment(*, actor, kind, body, visited_on, laboratory=None):
    require_staff(actor)
    lock_enabled(services.MODULE)
    actor = _manager(actor)
    values = _details(kind, body, visited_on, laboratory)
    assessment = ExternalAssessment.objects.create(created_by=actor, **values)
    history.track(FAMILY, assessment, created=True)
    record_event(
        actor=actor,
        action="external_assessment.created",
        obj=assessment,
        after=_visit_payload(assessment),
    )
    return assessment


@acting_change
@history.change
def update_assessment(
    *, actor, assessment, expected_revision, kind, body, visited_on, laboratory, reason
):
    assessment, actor = lock_assessment(actor, assessment, expected_revision)
    before = _visit_payload(assessment)
    values = _details(kind, body, visited_on, laboratory, assessment.laboratory_id)
    if visited_on > assessment.visited_on:
        earliest = (
            assessment.findings.filter(withdrawn_at__isnull=True, due_on__lt=visited_on)
            .order_by("due_on", "pk")
            .first()
        )
        if earliest:
            guidance = (
                "Check the due date on the finding and correct it first if necessary."
                if earliest.is_open
                else "This finding is complete and its due date is fixed."
            )
            raise ValidationError(
                {
                    "visited_on": f"Choose a date on or before {earliest.due_on} because of "
                    f"finding {earliest.number}. {guidance}"
                }
            )
    for key, value in values.items():
        setattr(assessment, key, value)
    after = _visit_payload(assessment)
    if after == before:
        raise ValidationError("Change at least one assessment detail.")
    _record_change(
        actor, assessment, "external_assessment.updated", reason=reason, before=before, after=after
    )
    return assessment


def _owner(owner):
    pk = getattr(owner, "pk", None)
    # The assessment is already held. Avoid waiting behind a change to this
    # account's access, and keep the role valid through commit.
    if pk is not None and not try_hold_access([pk]):
        raise ValidationError({"owner": "Someone is editing this account. Try again."})
    current = human_accounts(User.objects.filter(pk=pk, is_active=True, client=None)).first()
    if not current or not has_role(current, *ROLES):
        raise ValidationError({"owner": "Choose an active staff member as the owner."})
    return current


def _finding_values(assessment, reference, statement, due_on, owner, plan):
    if type(due_on) is not date or due_on < assessment.visited_on:
        raise ValidationError({"due_on": "Enter a due date on or after the visit date."})
    return {
        "reference": services._text(reference, "reference", "A reference", limit=80),
        "statement": services._text(statement, "statement", "The finding"),
        "due_on": due_on,
        "owner": _owner(owner),
        "plan": services._text(plan, "plan", "A plan of correction"),
    }


def _finding_payload(finding):
    return {
        "finding_id": finding.pk,
        "reference": finding.reference,
        "statement": finding.statement,
        "due_on": finding.due_on.isoformat(),
        "owner_id": finding.owner_id,
        "plan": finding.plan,
    }


@acting_change
@history.change
def add_finding(
    *, actor, assessment, expected_revision, reference, statement, due_on, owner, plan, reason=""
):
    assessment, actor = lock_assessment(actor, assessment, expected_revision)
    values = _finding_values(assessment, reference, statement, due_on, owner, plan)
    finding = assessment.findings.create(created_by=actor, **values)
    _record_change(
        actor,
        assessment,
        "external_assessment.finding_added",
        reason=reason,
        after=_finding_payload(finding),
    )
    return finding


@acting_change
@history.change
def update_finding(
    *,
    actor,
    assessment,
    expected_revision,
    finding,
    reference,
    statement,
    due_on,
    owner,
    plan,
    reason,
):
    assessment, actor = lock_assessment(actor, assessment, expected_revision)
    finding = lock_finding(assessment, finding)
    before = _finding_payload(finding)
    values = _finding_values(assessment, reference, statement, due_on, owner, plan)
    for key in ("statement", "plan"):
        values[key] = services.kept_text(values[key], getattr(finding, key))
    for key, value in values.items():
        setattr(finding, key, value)
    after = _finding_payload(finding)
    if before == after:
        raise ValidationError("Change at least one finding detail.")
    finding.save()
    _record_change(
        actor,
        assessment,
        "external_assessment.finding_updated",
        reason=reason,
        before=before,
        after=after,
    )
    return finding


@acting_change
@history.change
def complete_finding(*, actor, assessment, expected_revision, finding, completion_note, reason=""):
    assessment, actor = lock_assessment(actor, assessment, expected_revision)
    finding = lock_finding(assessment, finding)
    finding.completion_note = services._text(
        completion_note, "completion_note", "A completion note"
    )
    finding.completed_by, finding.completed_at = actor, timezone.now()
    finding.save(update_fields=["completed_by", "completed_at", "completion_note"])
    _record_change(
        actor,
        assessment,
        "external_assessment.finding_completed",
        reason=reason,
        after={"finding_id": finding.pk, "completion_note": finding.completion_note},
    )
    return finding


@acting_change
@history.change
def withdraw_finding(*, actor, assessment, expected_revision, finding, reason):
    assessment, actor = lock_assessment(actor, assessment, expected_revision)
    finding = lock_finding(assessment, finding)
    finding.withdrawal_reason = services._text(reason, "reason", "A reason", limit=1000)
    finding.withdrawn_by, finding.withdrawn_at = actor, timezone.now()
    finding.save(update_fields=["withdrawn_by", "withdrawn_at", "withdrawal_reason"])
    _record_change(
        actor,
        assessment,
        "external_assessment.finding_withdrawn",
        reason=reason,
        after={"finding_id": finding.pk},
    )
    return finding
