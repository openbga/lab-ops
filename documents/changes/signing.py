"""Approval of one frozen proposal. Its origin and later evidence are outside the decision."""

import json

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from core import history, signing_policy, signoffs
from core.models import SignOffMeaning
from core.signing import signing_attempt
from documents.services import digest_shown

from . import selectors, services
from .models import ChangeRecord, ChangeState

KIND = "change_approval"
RECORD_TYPE = ChangeRecord._meta.label_lower


def _facts(change, plan):
    return {
        "number": change.number,
        "plan_number": plan.number,
        "title": plan.title,
        "description": plan.description,
        "rationale": plan.rationale,
        "impact": plan.impact,
        "approver_id": plan.approver_id,
        "effective_on": plan.effective_on.isoformat(),
        "deviation": plan.deviation,
        "justification": plan.justification,
        "scope_limit": plan.scope_limit,
        "ends_on": plan.ends_on.isoformat() if plan.ends_on else None,
        "documents": list(plan.documents.values("number", "title")),
        "training_topics": list(plan.training.values_list("topic", flat=True)),
    }


def _digest(facts, actor):
    # The page shows the username and roles as well as the signer's printed name.
    return digest_shown(
        {"plan": facts, "username": actor.username, "roles": signoffs.roles_label(actor)}, actor
    )


def _contributors(change):
    return {change.created_by_id, *change.plans.values_list("created_by_id", flat=True)}


def preview(change, actor):
    """Show the named manager exactly what they can approve, including any policy restriction."""
    try:
        actor = selectors.require_manager(actor)
    except PermissionDenied:
        return None
    draft = ChangeRecord.objects.filter(pk=change.pk, state=ChangeState.DRAFT).first()
    if draft is None:
        return None
    plan = selectors.current_plan(draft)
    if actor.pk != plan.approver_id:
        return None
    independent = signing_policy.is_independent(KIND)
    facts = _facts(draft, plan)
    return {
        "kind": KIND,
        "meaning": SignOffMeaning.APPROVED.label,
        "facts": facts,
        "digest": _digest(facts, actor),
        "independent": independent,
        "eligible": not independent or actor.pk not in _contributors(draft),
    }


@signing_attempt
@transaction.atomic
@history.change
def approve(*, actor, change, expected_revision, shown_digest, proof, request_ref="", reason=""):
    actor, change, plan = services.lock_change(actor, change, expected_revision)
    if actor.pk != plan.approver_id:
        raise PermissionDenied("Only the named approver can approve this change.")
    if change.state != ChangeState.DRAFT:
        raise ValidationError("Only a draft can be approved.")
    facts = _facts(change, plan)
    if shown_digest != _digest(facts, actor):
        raise ValidationError(
            "The plan or your signing details changed. Review the approval page again."
        )
    change.approval = signoffs.sign(
        signer=actor,
        kind=KIND,
        meaning=SignOffMeaning.APPROVED,
        record_type=RECORD_TYPE,
        record_id=change.pk,
        record_revision=change.revision,
        facts=facts,
        contributors=_contributors(change),
        proof=proof,
        request_ref=request_ref,
    )
    change.state = ChangeState.APPROVED
    return services.save_change(actor, change, "approved", reason)


def signature_intact(change, row):
    """Every draft revision has one plan. Approval and a possible final save keep that plan."""
    if (
        not row
        or row.pk != change.approval_id
        or row.kind != KIND
        or row.version != 2
        or row.meaning != SignOffMeaning.APPROVED
        or row.record_type != RECORD_TYPE
        or row.record_id != change.pk
        or change.state == ChangeState.DRAFT
        or not signoffs.intact(row)
    ):
        return False
    plan = selectors.current_plan(change)
    if (
        row.signed_by_id != plan.approver_id
        or row.record_revision != plan.number
        or change.revision != plan.number + (1 if change.state == ChangeState.APPROVED else 2)
    ):
        return False
    # Compare JSON so a boolean cannot stand in for an integer or vice versa.
    return json.dumps(signoffs.signed(row).get("record"), sort_keys=True) == json.dumps(
        _facts(change, plan), sort_keys=True
    )


def intact(change):
    return signature_intact(change, change.approval)
