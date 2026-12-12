"""Validation planning. A signature freezes a revision and its requirements."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from django.utils.crypto import constant_time_compare

from accounts.roles import VALIDATION_PLAN_CAPABILITY, has_capability
from core import history, signoffs
from core.models import AuditEvent, SignOffMeaning
from core.signing import signing_attempt
from documents.services import digest_shown

from . import plan_evidence
from .common import (
    check_internal_password,
    event,
    lock_actor,
    lock_risk,
    lock_system,
    lock_version,
    require_worker,
    text,
    version_facts,
)
from .models import Requirement, SoftwareVersion, ValidationPlan

Method = Requirement.Method
EVIDENCE_METHODS = {Method.SUPPLIER, Method.EARLIER}
SIGNED_RECORD = ValidationPlan._meta.label_lower
NOT_VALIDATING = "Only a version under validation can have a new or changed plan."
NEEDS_DRAFT = "Only the current draft can be changed or approved."
NEEDS_REQUIREMENT = "Add at least one requirement before approval."
PLAN_CHANGED = "What you were shown has changed. Review the plan again before signing."


def plans_for(version):
    return version.plans.select_related("sign_off", "created_by", "source").prefetch_related(
        Prefetch(
            "requirements", queryset=Requirement.objects.select_related("risk_level", "evidence")
        )
    )


def latest_plan(version):
    return plans_for(version).first()


def requirement_facts(item):
    return {
        "id": item.pk,
        "source_id": item.source_id,
        "description": item.description,
        "risk_level": item.risk_level.name,
        "method": item.method,
        "rationale": item.rationale,
        "evidence": plan_evidence.evidence_facts(item.evidence) if item.evidence_id else None,
    }


def plan_facts(plan):
    return {
        "version": version_facts(plan.version),
        "plan_id": plan.pk,
        "number": plan.number,
        "source_id": plan.source_id,
        "approach": plan.approach,
        "reason": plan.reason,
        "requirements": [requirement_facts(item) for item in plan.requirements.all()],
    }


def approval_holds(plan):
    """Verify both the stored signature and that it covers these precise facts."""
    if not plan or not plan.is_approved:
        return False
    signature = plan.sign_off
    return (
        signature.record_type == SIGNED_RECORD
        and signature.record_id == plan.pk
        and signature.meaning == SignOffMeaning.APPROVED
        and (signature.version == 1 or signature.kind == "eval_plan")
        and signoffs.intact(signature)
        and signoffs.signed(signature).get("record") == plan_facts(plan)
    )


def approved_plan(version):
    """A newer draft ends reliance on any earlier revision for new work."""
    plan = latest_plan(version)
    return plan if approval_holds(plan) else None


def require_approved_plan(version):
    plan = approved_plan(version)
    if not plan:
        raise ValidationError("The latest plan needs a verifiable approval first.")
    return plan


def _lock_work(actor, pk, revision, version_pk, *, signing=False):
    actor = lock_actor(actor)
    system = lock_system(pk, revision)
    if signing:
        require_approver(actor)
    else:
        require_worker(actor, system)
    version = lock_version(system, version_pk)
    if version.status != SoftwareVersion.Status.VALIDATING:
        raise ValidationError(NOT_VALIDATING)
    history.track("eval", system)
    return actor, version


def _draft(version, plan_pk):
    plan = get_object_or_404(version.plans.select_for_update(), pk=plan_pk)
    if plan.is_approved or version.plans.filter(number__gt=plan.number).exists():
        raise ValidationError(NEEDS_DRAFT)
    return plan


def _copy(actor, version, source, *, number, reason, approach):
    plan = ValidationPlan.objects.create(
        version=version,
        number=number,
        source=source,
        approach=approach,
        reason=reason,
        created_by=actor,
    )
    if source:
        Requirement.objects.bulk_create(
            Requirement(
                plan=plan,
                source=item,
                description=item.description,
                risk_level=item.risk_level,
                method=item.method,
                rationale=item.rationale,
                evidence=item.evidence,
            )
            for item in source.requirements.all()
        )
    return plan


def clone_plan(actor, version, source, *, reason):
    """Carry a released plan into a new version in the change notice's locked transaction.

    Its caller holds the actor, module and system, and records this copy in the notice's event.
    Resolve the source again by relationship so an unrelated plan cannot be copied.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("Copy a plan within the change notice transaction.")
    require_worker(actor, version.system)
    if (
        version.status != SoftwareVersion.Status.VALIDATING
        or version.plans.exists()
        or not version.previous_id
        or version.previous.system_id != version.system_id
        or version.previous.status != SoftwareVersion.Status.APPROVED
    ):
        raise ValidationError("Only a new version can carry over an earlier plan.")
    original = require_approved_plan(version.previous)
    if original != source:
        raise ValidationError("Use the plan of the last version approved for use.")
    return _copy(
        actor,
        version,
        original,
        number=1,
        reason=text(reason, "reason"),
        approach=original.approach,
    )


@transaction.atomic
@history.change
def start_plan(*, actor, pk, revision, version_pk, approach="", reason=""):
    actor, version = _lock_work(actor, pk, revision, version_pk)
    previous = latest_plan(version)
    if previous and not approval_holds(previous):
        raise ValidationError("The latest plan needs approval before a new revision can start.")
    reason = text(reason, "reason")
    plan = _copy(
        actor,
        version,
        previous,
        number=previous.number + 1 if previous else 1,
        reason=reason,
        approach=text(approach, "approach", required=False),
    )
    # Load the copied risk levels and evidence together for the history entry.
    facts = plan_facts(latest_plan(version) if previous else plan)
    event(actor, version.system, "labeval.plan_started", after=facts, reason=reason)
    return plan


@transaction.atomic
@history.change
def edit_plan(*, actor, pk, revision, version_pk, plan_pk, approach, reason):
    actor, version = _lock_work(actor, pk, revision, version_pk)
    plan = _draft(version, plan_pk)
    before = {"plan_id": plan.pk, "approach": plan.approach}
    plan.approach = text(approach, "approach", required=False)
    if before["approach"] == plan.approach:
        raise ValidationError("Change the testing approach before saving.")
    plan.save(update_fields=["approach"])
    event(
        actor,
        version.system,
        "labeval.plan_edited",
        before=before,
        after={"plan_id": plan.pk, "approach": plan.approach},
        reason=text(reason, "reason"),
    )
    return plan


def _populate(item, *, actor, description, risk_level, method, rationale="", evidence=None):
    item.description = text(description, "description")
    item.risk_level = lock_risk(risk_level)
    if method not in Method.values:
        raise ValidationError({"method": "Choose how to check this requirement."})
    item.method = method
    item.rationale = text(rationale, "rationale", required=method != Method.TEST)
    if method in EVIDENCE_METHODS:
        if evidence:
            try:
                (item.evidence,) = plan_evidence.save_files(actor, [evidence])
            except ValidationError as exc:
                raise ValidationError({"evidence": exc.messages}) from exc
        if not item.evidence_id:
            raise ValidationError({"evidence": "Attach the evidence you are relying on."})
    elif evidence:
        raise ValidationError({"evidence": "Attach a file only for supplier or earlier evidence."})
    else:
        item.evidence = None
    item.save()


def _facts(item):
    return {"plan_id": item.plan_id, "requirement": requirement_facts(item)}


@transaction.atomic
@history.change
def add_requirement(*, actor, pk, revision, version_pk, plan_pk, reason="", **fields):
    actor, version = _lock_work(actor, pk, revision, version_pk)
    plan = _draft(version, plan_pk)
    item = Requirement(plan=plan)
    _populate(item, actor=actor, **fields)
    event(
        actor,
        version.system,
        "labeval.requirement_added",
        after=_facts(item),
        reason=text(reason, "reason"),
    )
    return item


@transaction.atomic
@history.change
def edit_requirement(*, actor, pk, revision, version_pk, plan_pk, requirement_pk, reason, **fields):
    actor, version = _lock_work(actor, pk, revision, version_pk)
    plan = _draft(version, plan_pk)
    item = get_object_or_404(plan.requirements, pk=requirement_pk)
    before = _facts(item)
    _populate(item, actor=actor, **fields)
    if before == _facts(item):
        raise ValidationError("Change the requirement before saving.")
    event(
        actor,
        version.system,
        "labeval.requirement_edited",
        before=before,
        after=_facts(item),
        reason=text(reason, "reason"),
    )
    return item


@transaction.atomic
@history.change
def remove_requirement(*, actor, pk, revision, version_pk, plan_pk, requirement_pk, reason):
    actor, version = _lock_work(actor, pk, revision, version_pk)
    plan = _draft(version, plan_pk)
    item = get_object_or_404(plan.requirements, pk=requirement_pk)
    before = _facts(item)
    item.delete()
    event(
        actor,
        version.system,
        "labeval.requirement_removed",
        before=before,
        after={"plan_id": plan.pk},
        reason=text(reason, "reason"),
    )
    return plan


def may_approve(user):
    return has_capability(user, VALIDATION_PLAN_CAPABILITY)


def require_approver(user):
    if not may_approve(user):
        raise PermissionDenied("Only a validation plan approver can sign.")


def signing_key(actor, plan):
    return digest_shown(
        {
            "plan": plan_facts(plan),
            "username": actor.username,
            "roles": signoffs.roles_label(actor),
        },
        actor,
    )


def contributors(version, plan_ids):
    """A revision can copy earlier work. Keep its authors even after reassignment.

    The system lock covers these rows and the events that attribute draft edits.
    """
    lineage = {
        pk: (source, author)
        for pk, source, author in ValidationPlan.objects.filter(
            version__system_id=version.system_id
        ).values_list("pk", "source_id", "created_by_id")
    }
    authors = {version.created_by_id}
    included = set()
    for pk in plan_ids:
        while pk and pk not in included:
            included.add(pk)
            pk, author = lineage[pk]
            authors.add(author)
    authors.update(
        AuditEvent.objects.filter(
            object_type=version.system._meta.label_lower,
            object_id=str(version.system_id),
            after__plan_id__in=included,
            action__in=[
                "labeval.plan_edited",
                "labeval.requirement_added",
                "labeval.requirement_edited",
                "labeval.requirement_removed",
            ],
        ).values_list("actor_id", flat=True)
    )
    authors.update(
        Requirement.objects.filter(plan_id__in=plan_ids, evidence__isnull=False).values_list(
            "evidence__uploaded_by_id", flat=True
        )
    )
    return authors


@signing_attempt
@transaction.atomic
@history.change
def approve_plan(
    *,
    actor,
    pk,
    revision,
    version_pk,
    plan_pk,
    shown,
    reason="",
    proof=None,
    password_hash=None,
    request_ref="",
):
    actor, version = _lock_work(actor, pk, revision, version_pk, signing=True)
    plan = _draft(version, plan_pk)
    actor.refresh_from_db()
    require_approver(actor)
    if proof is None:
        check_internal_password(actor, password_hash)
    plan = plans_for(version).get(pk=plan.pk)
    if not plan.requirements.all():
        raise ValidationError(NEEDS_REQUIREMENT)
    if not shown or not constant_time_compare(shown, signing_key(actor, plan)):
        raise ValidationError(PLAN_CHANGED)
    if hold := plan_evidence.requirement_hold(plan.requirements.all()):
        raise ValidationError(hold)
    signature = signoffs.sign(
        signer=actor,
        proof=proof,
        kind="eval_plan",
        record_revision=version.system.revision,
        contributors=contributors(version, {plan.pk}),
        meaning=SignOffMeaning.APPROVED,
        record_type=SIGNED_RECORD,
        record_id=plan.pk,
        facts=plan_facts(plan),
        request_ref=request_ref,
    )
    plan.sign_off = signature
    plan.save(update_fields=["sign_off"])
    event(
        actor,
        version.system,
        "labeval.plan_approved",
        reason=text(reason, "reason"),
        after={
            "plan_id": plan.pk,
            "number": plan.number,
            "version_id": version.pk,
            "sign_off": signature.pk,
            "meaning": signature.meaning,
            "signer_roles": signature.signer_roles,
            "signed_at": signature.signed_at.isoformat(),
            "checksum": signature.checksum,
        },
    )
    return plan
