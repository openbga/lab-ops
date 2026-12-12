"""Ordinary workflow and simultaneous edits of synthetic audits on PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import Client

from core import signoffs
from core.models import AuditEvent, SignOff
from internal_audits import services
from internal_audits.models import AuditSettings, AuditStatus
from internal_audits.tests.conftest import fresh, go, prepare_and_sign, tomorrow
from internal_audits.tests.test_pages import form_inputs, url
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.django_db


def browser_for(user):
    browser = Client()
    browser.force_login(user)
    return browser


def finding_data(**changes):
    return {
        "statement": "The synthetic packing list is incomplete.",
        "finding_class": "Missing record",
        "requirement": "SYN-4, packing lists",
        "evidence": "Synthetic sheet 12",
        **changes,
    }


def save_classes(actor, revision, *, action="", other=""):
    return services.save_settings(
        actor=actor,
        expected_revision=revision,
        action_classes=action,
        other_classes=other,
        reason="Apply the revised classification list.",
    )


def test_changing_team_mid_audit_requires_new_statements_before_the_report(
    make_audit, plan_args, team, sup, aud
):
    audit = make_audit(auditors=[aud])
    new_team = Team.objects.create(slug="review-packing", name="Review packing")
    TeamMembership.objects.create(team=team, user=sup)
    TeamMembership.objects.create(team=new_team, user=aud)
    go(services.state_independence, sup, audit, reason="Reviewed another shift.")
    go(
        services.state_independence,
        aud,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    reason = "The packing staff took responsibility."
    go(
        services.update_plan,
        sup,
        audit,
        **{**plan_args, "team": new_team, "lead": aud, "auditors": [sup], "reason": reason},
    )

    previous = audit.auditors.get(user=sup, removed_at__isnull=False)
    assert previous.is_lead and previous.stated_in_team
    assert previous.statement_reason == "Reviewed another shift."
    assert services.live_auditors(audit).filter(stated_at__isnull=True).count() == 2
    event = AuditEvent.objects.get(action="internal_audit.plan_updated")
    assert event.reason == reason
    assert event.after["statements_cleared_for"] == sorted([sup.pk, aud.pk])

    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    with pytest.raises(ValidationError, match="Every auditor makes their statement"):
        prepare_and_sign(aud, audit, summary="Packing reviewed.")
    with pytest.raises(ValidationError, match="reason you audit it"):
        go(services.state_independence, aud, audit)
    go(services.state_independence, aud, audit, reason="Packing was done by another shift.")
    reported = prepare_and_sign(aud, audit, summary="Packing reviewed.")
    report = SignOff.objects.get(pk=reported.report_sign_off_id)
    assert report.signed_by.username == "audit_approver"
    facts = signoffs.signed(report)["record"]
    assert facts["audit"]["team"]["team_name"] == new_team.name
    assert [(row["lead"], row["in_team"]) for row in facts["auditors"]] == [
        (True, True),
        (False, False),
    ]


def test_question_numbers_notes_and_the_report_keep_the_last_answer(make_audit, sup, aud):
    audit = make_audit(auditors=[aud])
    first, removed = go(
        services.add_questions,
        sup,
        audit,
        questions="Label?\nSeal?",
        reason="Cover the planned checks.",
    )
    go(services.remove_question, sup, audit, question=removed, reason="Outside the revised scope.")
    (third,) = go(
        services.add_questions, aud, audit, questions="Sheet?", reason="Cover the planned checks."
    )
    assert [first.number, removed.number, third.number] == [1, 2, 3]
    assert fresh(removed).removed_by == sup
    go(
        services.state_independence,
        aud,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    go(
        services.answer_question,
        aud,
        audit,
        question=first,
        answer="conforming",
        reason="Record the outcome of the inspection.",
    )
    with pytest.raises(ValidationError, match="Answer every question"):
        prepare_and_sign(sup, audit, summary="Synthetic conclusion.")
    for answer in ("finding", "observation", "not_examined"):
        with pytest.raises(ValidationError, match="A note is required"):
            go(
                services.answer_question,
                aud,
                audit,
                question=third,
                answer=answer,
                note="  ",
                reason="Record the outcome of the inspection.",
            )
    go(
        services.answer_question,
        aud,
        audit,
        question=third,
        answer="finding",
        note="Sheet absent.",
        reason="Record the outcome of the inspection.",
    )
    go(
        services.answer_question,
        sup,
        audit,
        question=third,
        answer="observation",
        note="Sheet was filed on another shelf.",
        reason="Record the outcome of the inspection.",
    )
    event = AuditEvent.objects.get(action="internal_audit.question_answered", actor=sup)
    assert (event.before["answer"], event.after["answer"]) == ("finding", "observation")
    assert event.before["note"] == "Sheet absent."
    reported = prepare_and_sign(sup, audit, summary="Synthetic conclusion.")
    facts = signoffs.signed(SignOff.objects.get(pk=reported.report_sign_off_id))["record"]
    assert [(q["number"], q["answer"]) for q in facts["questions"]] == [
        (1, "Conforming"),
        (3, "Observation"),
    ]
    assert facts["questions"][1]["by"]["id"] == sup.pk
    assert facts["questions"][1]["note"] == event.after["note"]


@pytest.mark.parametrize("acknowledge_first", [True, False], ids=["ack-first", "closure-first"])
def test_historical_class_and_live_link_govern_closure(
    make_audit, manager, sup, aud, acknowledge_first
):
    audit = make_audit(auditors=[aud])
    go(
        services.state_independence,
        aud,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    settings = save_classes(sup, 0, action="Missing record")
    with pytest.raises(ValidationError, match="needs a date"):
        go(
            services.record_finding,
            aud,
            audit,
            **finding_data(),
            reason="Document the inspection evidence.",
        )
    action = go(
        services.record_finding,
        aud,
        audit,
        **finding_data(respond_by=tomorrow()),
        reason="Document the inspection evidence.",
    )
    save_classes(sup, settings.revision, other="Missing record")
    edited = go(
        services.update_finding,
        aud,
        audit,
        finding=action,
        **finding_data(respond_by=action.respond_by, evidence="Synthetic sheet 13"),
        reason="Clarify the evidence collected.",
    )
    assert edited.needs_action and edited.finding_class == "Missing record"
    later = go(
        services.record_finding,
        aud,
        audit,
        **finding_data(),
        reason="Document the inspection evidence.",
    )
    assert not later.needs_action and later.respond_by is None
    go(services.withdraw_finding, aud, audit, finding=later, reason="Duplicate observation.")
    prepare_and_sign(sup, audit, summary="All synthetic sheets reviewed.")

    if acknowledge_first:
        go(services.acknowledge, manager, audit, reason="I have reviewed the approved report.")
    assert fresh(audit).status == AuditStatus.REPORTED
    capa = go(
        services.open_capa,
        sup,
        audit,
        finding=action,
        title="Packing check",
        problem="Synthetic packing sheet needs correction.",
        reason="Plan corrective action.",
    )
    old_link = action.links.get(capa=capa)
    go(services.unlink_record, manager, audit, link=old_link, reason="Confirm the reference.")
    with pytest.raises(ValidationError, match="Link the nonconformance or CAPA"):
        go(
            services.close_finding,
            aud,
            audit,
            finding=action,
            note="Checked.",
            reason="The correction has been checked.",
        )
    new_link = go(
        services.link_record,
        manager,
        audit,
        finding=action,
        number=capa.number,
        reason="Track follow-up work.",
    )
    go(
        services.close_finding,
        aud,
        audit,
        finding=action,
        note="Checked against the new sheet.",
        reason="The correction has been checked.",
    )
    if not acknowledge_first:
        assert fresh(audit).status == AuditStatus.REPORTED
        go(services.acknowledge, manager, audit, reason="I have reviewed the approved report.")
    assert fresh(audit).status == AuditStatus.CLOSED
    assert fresh(capa).status == "open"
    assert fresh(old_link).removed_by == manager
    close = AuditEvent.objects.get(action="internal_audit.finding_closed")
    assert close.after["links"] == [new_link.pk]
    assert AuditEvent.objects.filter(action="internal_audit.closed").count() == 1


@pytest.mark.django_db(transaction=True)
def test_parallel_answers_from_two_auditors_share_one_audit_revision(make_audit, sup, aud):
    audit = make_audit(auditors=[aud])
    first, second = go(
        services.add_questions,
        sup,
        audit,
        questions="Sealed?\nLabelled?",
        reason="Cover the planned checks.",
    )
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(
        services.state_independence,
        aud,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    first_browser, second_browser = browser_for(sup), browser_for(aud)
    first_url = url("question-answer", audit.pk, first.pk)
    second_url = url("question-answer", audit.pk, second.pk)
    first_revision = form_inputs(first_browser.get(first_url))["expected_revision"]
    second_revision = form_inputs(second_browser.get(second_url))["expected_revision"]
    assert first_revision == second_revision

    second_save = partial(
        services.answer_question,
        actor=aud,
        audit=audit,
        expected_revision=second_revision,
        question=second,
        answer="observation",
        note="The label is on the lid.",
        reason="Record the label position.",
    )
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            services.answer_question(
                actor=sup,
                audit=audit,
                expected_revision=first_revision,
                question=first,
                answer="conforming",
                reason="Record the outcome of the inspection.",
            )
            pid, waiting = submit(pool, second_save)
            wait_until_finished_or_blocked(pid, waiting)
        with pytest.raises(ValidationError) as refusal:
            waiting.result(timeout=15)
    assert refusal.value.messages == [services.STALE]
    assert fresh(first).answer == "conforming" and fresh(second).answer == ""
    assert AuditEvent.objects.filter(action="internal_audit.question_answered").count() == 1
    retry = second_browser.post(
        second_url,
        {
            **form_inputs(second_browser.get(second_url)),
            "answer": "observation",
            "note": "The label is on the lid.",
        },
    )
    assert retry.status_code == 302
    assert fresh(second).answered_by == aud
    assert fresh(audit).revision == first_revision + 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("existing", [False, True], ids=["first-save", "existing-lists"])
def test_parallel_class_list_edits_show_the_stale_form_refusal(modules_on, sup, sup2, existing):
    if existing:
        save_classes(sup, 0, other="Initial class")
    first_browser, second_browser = browser_for(sup), browser_for(sup2)
    address = url("classes")
    first_revision = form_inputs(first_browser.get(address))["expected_revision"]
    second_revision = form_inputs(second_browser.get(address))["expected_revision"]
    assert first_revision == second_revision == int(existing)

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            save_classes(sup, first_revision, action="Missing record")
            pid, waiting = submit(pool, partial(save_classes, sup2, second_revision, other="Note"))
            wait_until_finished_or_blocked(pid, waiting)
        with pytest.raises(ValidationError) as refused:
            waiting.result(timeout=15)
    assert refused.value.messages == [services.SETTINGS_STALE]
    settings = AuditSettings.objects.get()
    assert (settings.revision, settings.action_classes) == (first_revision + 1, ["Missing record"])
    assert settings.other_classes == []
    assert (
        AuditEvent.objects.filter(action="internal_audit.classes_saved").count()
        == int(existing) + 1
    )
