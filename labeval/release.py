"""Readiness answers and two signatures on one software release decision.

Neither signature authorizes use by itself. Every system event advances the revision:
only the very next event can complete a decision. Anyone eligible can instead start
another one. Rejected and incomplete decisions remain in the history.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import BinaryField, Func, IntegerField
from django.shortcuts import get_object_or_404
from django.utils.crypto import constant_time_compare

from accounts.acting import share_access
from accounts.roles import ROLES, SOFTWARE_RELEASE_CAPABILITY, has_capability, has_role
from attachments import scanning
from core import history, signoffs
from core.models import SignOffMeaning
from core.signing import signing_attempt
from documents.services import day_of, digest_shown

from . import exceptions, plan_evidence, plans, testing
from .common import (
    check_internal_password,
    entry_contributors,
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

Capacity = ReleaseDecision.Capacity
Outcome = ReleaseDecision.Outcome
Status = SoftwareVersion.Status
RECORD_TYPE = SoftwareVersion._meta.label_lower
DECISION_CHANGED = "The signed record has changed. Review it and start a new decision."
STALE = "What you were shown has changed. Review the record again before signing."
NO_PLAN = "Release needs an approved plan. Check the signatures on all revisions."
CLOSED = "Only a version under validation can have a new decision."


@transaction.atomic
@history.change
def add_item(*, actor, pk, revision, version_pk, question, reason=""):
    actor, version = exceptions.lock_work(actor, pk, revision, version_pk)
    question = text(question, "question", 300)
    if version.readiness.filter(question=question).exists():
        raise ValidationError({"question": "This item is already on the list."})
    item = ReadinessItem.objects.create(version=version, question=question, created_by=actor)
    event(
        actor,
        version.system,
        "labeval.readiness_added",
        reason=text(reason, "reason"),
        after={"version": version.pk, "item": item.pk, "question": item.question},
    )
    return item


@transaction.atomic
@history.change
def answer_item(*, actor, pk, revision, version_pk, item_pk, note, reason=""):
    actor, version = exceptions.lock_work(actor, pk, revision, version_pk)
    item = get_object_or_404(version.readiness, pk=item_pk)
    previous = item.answers.first()
    note = text(note, "note")
    reason = text(reason, "reason")
    if previous and previous.note == note:
        raise ValidationError({"note": "Change the note before saving."})
    answer = ReadinessAnswer.objects.create(
        item=item, note=note, reason=reason if previous else "", created_by=actor
    )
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


def _meaning(decision, version=2):
    if decision.outcome != Outcome.REJECTED:
        return SignOffMeaning.APPROVED
    return SignOffMeaning.REVIEWED if version == 1 else SignOffMeaning.REJECTED


def _matches(signature, decision, record):
    owner = signature.pk == decision.owner_sign_off_id
    first = record["first_capacity"] == (Capacity.OWNER if owner else Capacity.QUALITY)
    return (
        signoffs.intact(signature)
        and signature.record_type == RECORD_TYPE
        and signature.record_id == decision.version_id
        and signature.meaning == _meaning(decision, signature.version)
        and (not owner or signature.signed_by_id == record.get("owner_id"))
        and (
            signature.version == 1
            or (
                signature.kind == "eval_release"
                and signature.record_revision == decision.revision + (0 if first else 1)
            )
        )
        and signoffs.signed(signature).get("record") == record
    )


def decision_holds(decision, *, facts=None):
    """Reconstruct the proposal from its first signature for superseded decisions.

    A release for use can additionally be checked against the approved version's facts.
    The proposal stays identical while the system revision advances between signings.
    """
    entries = [
        (capacity, signature)
        for capacity, signature in (
            (Capacity.OWNER, decision.owner_sign_off),
            (Capacity.QUALITY, decision.quality_sign_off),
        )
        if signature
    ]
    if not entries or decision.owner_sign_off_id == decision.quality_sign_off_id:
        return False
    first, signature = min(entries, key=lambda entry: entry[1].pk)
    if facts is None:
        if not signoffs.intact(signature):
            return False
        facts = signoffs.signed(signature).get("record")
        if not isinstance(facts, dict) or not isinstance(facts.get("version"), dict):
            return False
        if facts["version"].get("version_id") != decision.version_id:
            return False
    record = _decision_facts(decision, facts, first)
    return all(_matches(sig, decision, record) for _, sig in entries)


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
    if not decision_holds(decision, facts=facts):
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


def file_ids(facts):
    ids = set()
    for plan in facts["plans"]:
        ids.update(r["evidence"]["id"] for r in plan["requirements"] if r["evidence"])
        for test in plan["testing"]["tests"]:
            for run in test["runs"]:
                ids.update(e["id"] for e in run["evidence"])
    return ids


def checked_files(facts, *, report_only=False):
    """Stream each distinct file from an authorized release snapshot once, checking its bytes."""
    ids = file_ids(facts)
    files = scanning.with_scan_state(ValidationEvidence.objects.filter(pk__in=ids))
    if report_only:
        # Preserve the report's integrity check without bringing held bytes into the report.
        files = files.annotate(
            file_size=Func("blob__data", function="octet_length", output_field=IntegerField()),
            digest=Func("blob__data", function="sha256", output_field=BinaryField()),
        )
    else:
        files = files.select_related("blob")
    for file in files.iterator(chunk_size=1):
        if report_only:
            if file.file_size is None:
                raise ValidationError(plan_evidence.MISSING)
            if file.file_size != file.size or file.digest.hex() != file.sha256:
                raise ValidationError(plan_evidence.MISMATCH)
            yield file, None
        else:
            yield file, plan_evidence.evidence_bytes(file)
        ids.remove(file.pk)
    if ids:
        raise ValidationError(plan_evidence.MISSING)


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


def _release_contributors(version, facts, decision):
    authors = plans.contributors(version, {plan["plan_id"] for plan in facts["plans"]})
    for plan in facts["plans"]:
        for test in plan["testing"]["tests"]:
            authors.add(test["created_by"])
            authors.update(run["ran_by"] for run in test["runs"])
    authors.update(entry_contributors(facts["exceptions"], "resolution"))
    for item in facts["readiness"]:
        authors.add(item["created_by"])
        authors.update(answer["created_by"] for answer in item["answers"])
    first = decision.owner_sign_off or decision.quality_sign_off
    if first:
        authors.add(first.signed_by_id)
    return authors


@signing_attempt
@transaction.atomic
@history.change
def sign_release(
    *,
    actor,
    pk,
    revision,
    version_pk,
    capacity,
    shown,
    proof=None,
    password_hash=None,
    outcome="",
    reason="",
    limits="",
    decision_pk=None,
    request_ref="",
):
    """Take both access gates before system locks."""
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
    history.track("eval", system)
    facts = review(version)
    decision = None
    if decision_pk is not None:
        decision = get_object_or_404(decisions(version), pk=decision_pk)
        if outcome or reason or limits:
            raise ValidationError("A second signature cannot change the proposed decision.")
        record = confirmation_record(version, facts, decision, capacity)
    if not shown or not constant_time_compare(shown, _digest(actor, facts, decision)):
        raise ValidationError(STALE)
    proposal = decision
    if decision is None:
        decision = _start(version, facts, outcome, reason, limits)
        record = _decision_facts(decision, facts, capacity)
    try:
        for _ in checked_files(facts):
            pass
    except scanning.FileHeld as exc:
        raise ValidationError(f"Evidence unavailable. {exc}") from exc
    actor.refresh_from_db()
    if capacity not in capacities(actor, system):
        raise PermissionDenied
    if not constant_time_compare(shown, _digest(actor, facts, proposal)):
        raise ValidationError(STALE)
    if proof is None:
        check_internal_password(actor, password_hash)
    signature = signoffs.sign(
        signer=actor,
        proof=proof,
        kind="eval_release",
        record_revision=system.revision,
        contributors=_release_contributors(version, facts, decision),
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
