"""Readiness answers and two signatures on one software release decision.

Neither signature authorizes use by itself. Every system event advances the revision:
only the very next event can complete a decision. Anyone eligible can instead start
another one. Rejected and incomplete decisions remain in the history.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.crypto import constant_time_compare

from accounts.acting import share_access
from accounts.roles import ROLES, SOFTWARE_RELEASE_CAPABILITY, has_capability, has_role
from core import signoffs
from core.models import SignOffMeaning
from documents.services import day_of, digest_shown

from . import exceptions, plans, testing
from .common import (
    event,
    lock_actor,
    lock_system,
    lock_version,
    require_reader,
    text,
    version_facts,
)
from .models import (
    ReadinessAnswer,
    ReadinessItem,
    ReleaseDecision,
    SoftwareVersion,
    ValidationEvidence,
)
from .plan_evidence import evidence_bytes

Capacity = ReleaseDecision.Capacity
Outcome = ReleaseDecision.Outcome
Status = SoftwareVersion.Status
RECORD_TYPE = SoftwareVersion._meta.label_lower
DECISION_CHANGED = "The signed record has changed. Review it and start a new decision."
STALE = "What you were shown has changed. Review the record again before signing."
NO_PLAN = "Release needs an approved plan. Check the signatures on all revisions."
CLOSED = "Only a version under validation can have a new decision."


@transaction.atomic
def add_item(*, actor, pk, revision, version_pk, question):
    actor, version = exceptions.lock_work(actor, pk, revision, version_pk)
    question = text(question, "question", 300)
    if version.readiness.filter(question=question).exists():
        raise ValidationError({"question": "This item is already on the list."})
    item = ReadinessItem.objects.create(version=version, question=question, created_by=actor)
    event(
        actor,
        version.system,
        "labeval.readiness_added",
        after={"version": version.pk, "item": item.pk, "question": item.question},
    )
    return item


@transaction.atomic
def answer_item(*, actor, pk, revision, version_pk, item_pk, note, reason=""):
    actor, version = exceptions.lock_work(actor, pk, revision, version_pk)
    item = get_object_or_404(version.readiness, pk=item_pk)
    previous = item.answers.first()
    note = text(note, "note")
    reason = text(reason, "reason", required=bool(previous))
    if previous and previous.note == note:
        raise ValidationError({"note": "Change the note before saving."})
    answer = ReadinessAnswer.objects.create(item=item, note=note, reason=reason, created_by=actor)
    event(
        actor,
        version.system,
        "labeval.readiness_answered",
        before={"answer": previous.pk, "note": previous.note} if previous else None,
        after={"version": version.pk, "item": item.pk, "answer": answer.pk, "note": note},
        reason=reason,
    )
    return answer


def readiness_facts(version):
    return [
        {
            **exceptions.entry_facts(item),
            "question": item.question,
            "answers": [
                {**exceptions.entry_facts(a), "note": a.note, "reason": a.reason}
                for a in item.answers.all()
            ],
        }
        for item in version.readiness.prefetch_related("answers")
    ]


def review(version):
    """One reading of all revisions. A draft or invalid plan stops either signature."""
    revisions = []
    for plan in plans.plans_for(version):
        if not plans.approval_holds(plan):
            raise ValidationError(NO_PLAN)
        revisions.append(
            {
                **plans.plan_facts(plan),
                "sign_off": plan.sign_off_id,
                "checksum": plan.sign_off.checksum,
                "testing": testing.testing_facts(plan),
            }
        )
    if not revisions:
        raise ValidationError(NO_PLAN)
    return {
        "version": version_facts(version),
        "owner_id": version.system.owner_id,
        "revision": version.system.revision,
        "plans": revisions,
        "exceptions": exceptions.exception_facts(version),
        "readiness": readiness_facts(version),
    }


def gaps(facts):
    """Earlier test definitions can be superseded. A failed run still needs a disposition."""
    current = facts["plans"][0]["testing"]
    outstanding = []
    if current["uncovered"]:
        outstanding.append("Add tests for the uncovered requirements in the current plan.")
    if current["untested"]:
        outstanding.append("Record results for each test in the current plan.")
    if any(p["testing"]["failures"] for p in facts["plans"]):
        outstanding.append("Review every open failure, including those on earlier plans.")
    if any(not issue["resolution"] for issue in facts["exceptions"]):
        outstanding.append("Resolve every open exception.")
    if any(not item["answers"] for item in facts["readiness"]):
        outstanding.append("Answer every readiness item.")
    return outstanding


def requires_limits(facts):
    return any((issue["resolution"] or {}).get("limits") for issue in facts["exceptions"])


def capacities(user, system):
    if not has_role(user, *ROLES):
        return []
    allowed = []
    if user.pk == system.owner_id:
        allowed.append(Capacity.OWNER)
    if has_capability(user, SOFTWARE_RELEASE_CAPABILITY):
        allowed.append(Capacity.QUALITY)
    return allowed


def _digest(actor, facts, decision):
    return digest_shown(
        {
            "release": facts,
            "decision": decision.pk if decision else None,
            "first_signature": (
                (decision.owner_sign_off or decision.quality_sign_off).checksum
                if decision
                else None
            ),
            "username": actor.username,
            "roles": signoffs.roles_label(actor),
        },
        actor,
    )


def signing_key(actor, version, decision=None, *, facts=None):
    return _digest(actor, facts or review(version), decision)


def _decision_facts(decision, facts, first_capacity):
    return {
        **facts,
        "revision": decision.revision,
        "first_capacity": first_capacity,
        "outcome": decision.outcome,
        "reason": decision.reason,
        "limits": decision.limits,
    }


def _meaning(decision):
    return (
        SignOffMeaning.REVIEWED if decision.outcome == Outcome.REJECTED else SignOffMeaning.APPROVED
    )


def _matches(signature, decision, record):
    return (
        signoffs.intact(signature)
        and signature.record_type == RECORD_TYPE
        and signature.record_id == decision.version_id
        and signature.meaning == _meaning(decision)
        and signoffs.signed(signature).get("record") == record
    )


def decisions(version):
    return version.decisions.select_related("owner_sign_off", "quality_sign_off")


def approved_decision(version):
    """Verify an approved or subsequently retired version for an authorized reader.

    The system can have a different owner and revision today. Compare everything else
    to the permanent version history. File bytes are checked as the package reads them.
    """
    decision = (
        decisions(version)
        .filter(
            owner_sign_off__isnull=False,
            quality_sign_off__isnull=False,
            outcome__in=[Outcome.APPROVED, Outcome.LIMITED],
        )
        .first()
    )
    if (
        not decision
        or not version.approved_on
        or version.limits != decision.limits
        or version.status not in (Status.APPROVED, Status.RETIRED)
    ):
        raise ValidationError("This version has no complete approval for use.")
    facts = review(version)
    facts["owner_id"] = decision.owner_sign_off.signed_by_id
    first = (
        Capacity.OWNER
        if decision.owner_sign_off_id < decision.quality_sign_off_id
        else Capacity.QUALITY
    )
    record = _decision_facts(decision, facts, first)
    if not all(
        _matches(s, decision, record) for s in (decision.owner_sign_off, decision.quality_sign_off)
    ):
        raise ValidationError(DECISION_CHANGED)
    return decision


def _start(version, facts, outcome, reason, limits):
    if outcome not in Outcome.values:
        raise ValidationError({"outcome": "Choose a release outcome."})
    limits = text(limits, "limits", required=outcome == Outcome.LIMITED)
    if outcome != Outcome.LIMITED and limits:
        raise ValidationError({"limits": "State limits only for approval with limits."})
    if outcome != Outcome.REJECTED:
        outstanding = gaps(facts)
        if outstanding:
            raise ValidationError(outstanding)
        if outcome == Outcome.APPROVED and requires_limits(facts):
            raise ValidationError(
                {"outcome": "An accepted exception requires approval with limits."}
            )
    return ReleaseDecision(
        version=version,
        revision=version.system.revision,
        outcome=outcome,
        reason=text(reason, "reason"),
        limits=limits,
    )


def confirmation_record(version, facts, decision, capacity):
    if decision.complete or decision.revision + 1 != version.system.revision:
        raise ValidationError(DECISION_CHANGED)
    if capacity != decision.pending_capacity:
        raise ValidationError("The other signature is required.")
    first = decision.owner_sign_off or decision.quality_sign_off
    as_role = Capacity.OWNER if decision.owner_sign_off_id else Capacity.QUALITY
    if as_role not in capacities(first.signed_by, version.system):
        raise ValidationError("The first signer is no longer eligible. Start a new decision.")
    record = _decision_facts(decision, facts, as_role)
    if not _matches(first, decision, record):
        raise ValidationError(DECISION_CHANGED)
    return record


def checked_files(facts):
    """Stream each distinct file from an authorized release snapshot once, checking its bytes."""
    ids = set()
    for plan in facts["plans"]:
        ids.update(r["evidence"]["id"] for r in plan["requirements"] if r["evidence"])
        for test in plan["testing"]["tests"]:
            for run in test["runs"]:
                ids.update(e["id"] for e in run["evidence"])
    for file in (
        ValidationEvidence.objects.filter(pk__in=ids).select_related("blob").iterator(chunk_size=1)
    ):
        yield file, evidence_bytes(file)
        ids.remove(file.pk)
    if ids:
        raise ValidationError("An evidence file is missing.")


def _activate(version, limits, on):
    previous = version.system.versions.select_for_update().filter(status=Status.APPROVED).first()
    if getattr(previous, "pk", None) != version.previous_id:
        raise ValidationError("The previous approved version changed. Review this version again.")
    if previous:
        previous.status = Status.RETIRED
        previous.retired_on = on
        previous.save(update_fields=["status", "retired_on"])
    version.status = Status.APPROVED
    version.limits = limits
    version.approved_on = on
    version.save(update_fields=["status", "approved_on", "limits"])


@transaction.atomic
def sign_release(
    *,
    actor,
    pk,
    revision,
    version_pk,
    capacity,
    shown,
    password_hash,
    outcome="",
    reason="",
    limits="",
    decision_pk=None,
    request_ref="",
):
    """The form confirmed the password. Take both access gates before system locks."""
    if decision_pk is not None:
        require_reader(actor)
        prior = get_object_or_404(
            ReleaseDecision.objects.select_related("owner_sign_off", "quality_sign_off"),
            pk=decision_pk,
            version_id=version_pk,
            version__system_id=pk,
        )
        signer = prior.owner_sign_off or prior.quality_sign_off
        share_access([actor.pk, signer.signed_by_id])
    actor = lock_actor(actor)
    system = lock_system(pk, revision)
    if capacity not in capacities(actor, system):
        raise PermissionDenied("You cannot sign in this capacity.")
    version = lock_version(system, version_pk)
    if version.status != Status.VALIDATING:
        raise ValidationError(CLOSED)
    facts = review(version)
    decision = None
    if decision_pk is not None:
        decision = get_object_or_404(decisions(version), pk=decision_pk)
        if outcome or reason or limits:
            raise ValidationError("A second signature cannot change the proposed decision.")
        record = confirmation_record(version, facts, decision, capacity)
    if not shown or not constant_time_compare(shown, _digest(actor, facts, decision)):
        raise ValidationError(STALE)
    if decision is None:
        decision = _start(version, facts, outcome, reason, limits)
        record = _decision_facts(decision, facts, capacity)
    for _ in checked_files(facts):
        pass
    actor.refresh_from_db()
    if capacity not in capacities(actor, system):
        raise PermissionDenied
    if (
        not password_hash
        or not actor.has_usable_password()
        or not constant_time_compare(actor.password, password_hash)
    ):
        raise ValidationError({"confirm_password": "Your password changed. Enter it again."})
    signature = signoffs.sign(
        signer=actor,
        meaning=_meaning(decision),
        record_type=RECORD_TYPE,
        record_id=version.pk,
        facts=record,
        request_ref=request_ref,
    )
    if capacity == Capacity.OWNER:
        decision.owner_sign_off = signature
    else:
        decision.quality_sign_off = signature
    decision.save()
    after = {
        "version": version.pk,
        "decision": decision.pk,
        "outcome": decision.outcome,
        "limits": decision.limits,
        "capacity": capacity,
        "sign_off": signature.pk,
        "meaning": signature.meaning,
        "signed_at": signature.signed_at.isoformat(),
        "checksum": signature.checksum,
        "complete": decision.complete,
    }
    if decision.complete and decision.outcome != Outcome.REJECTED:
        _activate(version, decision.limits, day_of(signature.signed_at))
        after.update(
            approved_on=version.approved_on.isoformat(), replaced_version=version.previous_id
        )
    event(actor, system, "labeval.release_signed", after=after, reason=decision.reason)
    return decision
