"""The signing services of the previous release (1ee9c7e), for the rolling-deployment tests: a
worker of that release, still serving while this one is deployed, signs a report or an
acknowledgement without what was examined and the files. The five functions are copied verbatim
from internal_audits/services.py at 1ee9c7e (CI checks out one commit, so its history cannot be
read); the helpers they call are unchanged since and are taken from today's module."""

# ruff: noqa: F401, I001
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.acting import acting_change
from core import signoffs
from core.models import SignOffMeaning
from internal_audits.models import Answer, AuditStatus, Finding, finding_code
from internal_audits.services import (
    ACKNOWLEDGER,
    NOT_IN_PROGRESS,
    PLAN_FROZEN,
    SIGNED_RECORD,
    SIGNER,
    _close_if_done,
    _event,
    _hold_team,
    _lock,
    _save,
    _signer,
    _text,
    acknowledge_refusal,
    can_conduct,
    is_lead,
    live_auditors,
    live_questions,
    report_refusal,
    sign_off_payload,
)
from nonconformance.signing import (
    SIGNED_CHANGED,
    day,
    facts_digest,
    held_signer,
    hold_people,
    moment,
    person,
)
from teams.models import Team


def report_facts(audit):
    """What the lead auditor's report signs, as the signing page shows it: the audit's plan as it
    stands, its auditors and their statements, its checklist with the answers, and its findings
    (those withdrawn listed with the reason). People by id and name, dates as YYYY-MM-DD and times
    in UTC."""
    auditors = live_auditors(audit).select_related("user").order_by("-is_lead", "added_at", "pk")
    questions = live_questions(audit).select_related("answered_by").order_by("number")
    findings = (
        Finding.objects.filter(audit=audit)
        .select_related("recorded_by", "withdrawn_by", "question")
        .order_by("number")
    )
    labels = dict(Answer.choices)
    # The manager and the team read now, not from the audit instance (which keeps what it read
    # first): a reading after the signing's holds sees a name changed before them.
    from accounts.models import User

    manager = User.objects.get(pk=audit.manager_id)
    team = Team.objects.get(pk=audit.team_id)
    return {
        "audit": {
            "id": audit.pk,
            "number": audit.number,
            "title": audit.title,
            "areas": audit.areas,
            "processes": audit.processes,
            "requirements": audit.requirements,
            "criteria": audit.criteria,
            "planned_from": day(audit.planned_from),
            "planned_to": day(audit.planned_to),
            "team": {"team_id": team.pk, "team_name": team.name},
            "manager": person(manager),
            "started_at": moment(audit.started_at),
        },
        "auditors": [
            {
                "person": person(row.user),
                "lead": row.is_lead,
                "stated_at": moment(row.stated_at),
                "in_team": bool(row.stated_in_team),
                "reason": row.statement_reason,
            }
            for row in auditors
        ],
        "questions": [
            {
                "number": question.number,
                "text": question.text,
                "reference": question.reference,
                "answer": labels.get(question.answer, ""),
                "note": question.note,
                "by": person(question.answered_by),
                "at": moment(question.answered_at),
            }
            for question in questions
        ],
        "findings": [
            {
                "code": finding_code(audit.number, finding.number),
                "statement": finding.statement,
                "class": finding.finding_class,
                "needs_action": finding.needs_action,
                "requirement": finding.requirement,
                "evidence": finding.evidence,
                "respond_by": day(finding.respond_by),
                "question": finding.question.number if finding.question_id else None,
                "by": person(finding.recorded_by),
                "at": moment(finding.recorded_at),
            }
            for finding in findings
            if finding.withdrawn_at is None
        ],
        "withdrawn": [
            {
                "code": finding_code(audit.number, finding.number),
                "statement": finding.statement,
                "reason": finding.withdrawal_reason,
                "by": person(finding.withdrawn_by),
                "at": moment(finding.withdrawn_at),
            }
            for finding in findings
            if finding.withdrawn_at is not None
        ],
    }


@acting_change
def sign_report(
    *,
    actor,
    audit,
    expected_revision,
    summary,
    password_hash=None,
    shown_digest=None,
    request_ref="",
):
    """The lead auditor signs the report of an audit in progress (meaning Approved): report_facts
    and the summary typed with it. The audit moves to Reported, and its plan, auditors, checklist
    and findings no longer change. The caller checked the password entered at signing;
    `password_hash` is the stored hash that check accepted, and the account as held must still
    have it. `shown_digest` is facts_digest of the facts the page showed: the signing is refused
    when what it would sign differs."""
    audit, signer = _lock(actor, audit, expected_revision)
    if audit.status != AuditStatus.IN_PROGRESS:
        raise ValidationError(PLAN_FROZEN if audit.is_reported else NOT_IN_PROGRESS)
    if not is_lead(signer, audit) or not can_conduct(signer):
        raise PermissionDenied(SIGNER)
    _signer(signer, password_hash)
    if refusal := report_refusal(audit):
        raise ValidationError(refusal)
    summary = _text(summary, "summary", "The summary and conclusions")
    # Every change to an auditor, a question or a finding locks the audit first, so what is read
    # here is what is signed. The people it names and the signer are held, and both read again
    # under that hold, so a name signed is the person's name until this commits.
    hold_people(report_facts(audit), signer)
    _hold_team(audit)
    signer = held_signer(signer)
    _signer(signer, password_hash)
    facts = report_facts(audit)
    if shown_digest is not None and facts_digest(facts, signer) != shown_digest:
        raise ValidationError(SIGNED_CHANGED)
    sign_off = signoffs.sign(
        signer=signer,
        meaning=SignOffMeaning.APPROVED,
        record_type=SIGNED_RECORD,
        record_id=audit.pk,
        facts={**facts, "report": {"summary": summary}},
        request_ref=request_ref,
    )
    audit.summary = summary
    audit.status = AuditStatus.REPORTED
    audit.reported_at, audit.report_sign_off_id = sign_off.signed_at, sign_off.pk
    _save(audit)
    _event(
        signer,
        "internal_audit.report_signed",
        audit,
        before={"status": AuditStatus.IN_PROGRESS},
        after={"status": audit.status, "summary": summary, **sign_off_payload(sign_off)},
    )
    return audit


def acknowledgement_facts(audit, report_sign_off):
    """What the manager's acknowledgement signs: the report as it stands (report_facts, unchanged
    since it was signed except for names people have changed since), its summary, and the report's
    sign-off by id, signer, time and checksum."""
    return {
        **report_facts(audit),
        "report": {
            "summary": audit.summary,
            "sign_off_id": report_sign_off.pk,
            "signed_by": {"id": report_sign_off.signed_by_id, "name": report_sign_off.signer_name},
            "signed_at": moment(report_sign_off.signed_at),
            "checksum": report_sign_off.checksum,
        },
    }


def report_sign_off(audit):
    from core.models import SignOff

    if audit.report_sign_off_id is None:
        return None
    return SignOff.objects.filter(pk=audit.report_sign_off_id).first()


@acting_change
def acknowledge(
    *, actor, audit, expected_revision, password_hash=None, shown_digest=None, request_ref=""
):
    """The manager named on the audit acknowledges its signed report (meaning Acknowledged). The
    audit closes when every finding is closed."""
    audit, signer = _lock(actor, audit, expected_revision)
    if audit.status != AuditStatus.REPORTED or audit.acknowledged_at is not None:
        raise ValidationError(acknowledge_refusal(signer, audit) or ACKNOWLEDGER)
    if audit.manager_id != signer.pk:
        raise PermissionDenied(ACKNOWLEDGER)
    _signer(signer, password_hash)
    report = report_sign_off(audit)
    hold_people(acknowledgement_facts(audit, report), signer)
    _hold_team(audit)
    signer = held_signer(signer)
    _signer(signer, password_hash)
    facts = acknowledgement_facts(audit, report)
    if shown_digest is not None and facts_digest(facts, signer) != shown_digest:
        raise ValidationError(SIGNED_CHANGED)
    sign_off = signoffs.sign(
        signer=signer,
        meaning=SignOffMeaning.ACKNOWLEDGED,
        record_type=SIGNED_RECORD,
        record_id=audit.pk,
        facts=facts,
        request_ref=request_ref,
    )
    audit.acknowledged_at, audit.acknowledgement_sign_off_id = sign_off.signed_at, sign_off.pk
    _save(audit)
    _event(signer, "internal_audit.acknowledged", audit, after=sign_off_payload(sign_off))
    _close_if_done(signer, audit)
    return audit


# Copied verbatim from internal_audits/services.py at 11ae4cc (before the audit programme): what an
# audit event of a worker of that release records of the plan. The signing tests that build an
# audit on the 0001 schema patch it in, as that schema has no programme items.
def plan_payload(audit):
    """What an audit event records of the plan: its details by value and its people by id."""
    rows = list(live_auditors(audit).order_by("pk"))
    return {
        "title": audit.title,
        "areas": audit.areas,
        "processes": audit.processes,
        "requirements": audit.requirements,
        "criteria": audit.criteria,
        "planned_from": day(audit.planned_from),
        "planned_to": day(audit.planned_to),
        "team_id": audit.team_id,
        "manager_id": audit.manager_id,
        "lead_id": next((row.user_id for row in rows if row.is_lead), None),
        "auditor_ids": sorted(row.user_id for row in rows),
    }


@contextmanager
def pre_laboratory_worker():
    """Run the historical service fixtures against the 0001 or 0002 audit schema.

    The worker shares today's Audit class. Use only columns then available, and project
    the revision without traversing the later coverage and evidence tables.
    """
    from internal_audits import record_history, services
    from internal_audits.models import Audit

    fields = [field for field in Audit._meta.concrete_fields if field.name != "laboratory"]
    adapter = replace(
        record_history.ADAPTERS["audit"], fields=lambda audit: {"Revision": audit.revision}
    )
    current_facts = services.report_facts

    def old_facts(*args, **kwargs):
        facts = current_facts(*args, **kwargs)
        del facts["audit"]["laboratory_id"]
        return facts

    with (
        patch.object(Audit._meta, "concrete_fields", fields),
        patch.object(Audit._meta, "local_concrete_fields", fields),
        patch.object(Audit, "laboratory_id", None),
        patch.object(services, "report_facts", old_facts),
        patch.dict(record_history.ADAPTERS, audit=adapter),
    ):
        yield
