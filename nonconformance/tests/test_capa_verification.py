"""Verifying CAPA actions and giving them more time: who verifies and who decides, what each
refusal leaves unchanged, the Effectiveness check and closing waiting for verified actions, the
requests that lapse, the database's constraints and trigger, the pages and the demonstration data.
All data is synthetic."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from nonconformance import capa_services
from nonconformance.models import (
    Capa,
    CapaAction,
    CapaActionExtension,
    CapaActionState,
    CapaStatus,
)
from nonconformance.tests.pages import assert_counted_panel
from nonconformance.tests.test_capa_services import (
    CLOSED,
    STALE,
    TODAY,
    add,
    approve,
    audit_count,
    check,
    close,
    cur,
    events,
    finish,
    fresh,
    investigate,
    rev,
    row,
    status,
    submit,
    to_checked,
    to_effectiveness,
    to_implementing,
    verify,
)

pytestmark = pytest.mark.django_db

names = pytest.mark.parametrize


@pytest.fixture
def helper(make_user):
    """A technical staff member who owns nothing and is assigned nothing."""
    return make_user("helper", "technical")


@pytest.fixture
def ctx(module_on, lead, lead2, agent, tech, helper, admin, make_user):
    """An independent supervisor opens the CAPA. The agent owns it."""
    capa = capa_services.raise_capa(
        actor=make_user("verification-intake", "supervisor"),
        title="Repeated label errors",
        problem="Tubes were labelled from a stale list three times this month.",
        origin="trend",
        owner=agent,
    )
    return SimpleNamespace(
        capa=capa,
        lead=lead,
        lead2=lead2,
        agent=agent,
        tech=tech,
        helper=helper,
        admin=admin,
        action=None,
    )


def done(c, **extra):
    """An approved plan with one action marked done by its person (`tech`)."""
    to_implementing(c)
    c.action = fresh(c.action)
    return finish(c, **extra)


def verify_as(
    c, actor, result="verified", note="Confirmed against the completed log.", revision=None
):
    return capa_services.verify_action(
        actor=actor,
        capa=cur(c),
        expected_revision=rev(c) if revision is None else revision,
        action=c.action,
        result=result,
        note=note,
    )


def event(action):
    return AuditEvent.objects.get(action=action)


# ------------------------------------------------------------------------------ verifying


@names("actor_name", ["agent", "lead", "lead2", "admin"])
def test_the_owner_or_a_supervisor_verifies_a_done_action(ctx, actor_name):
    done(ctx)
    before = rev(ctx)
    actor = getattr(ctx, actor_name)
    verified = verify_as(ctx, actor, note="Read the signed training log.")
    assert verified.state == CapaActionState.VERIFIED
    assert verified.verified_by == actor and verified.verified_at is not None
    assert verified.verification_note == "Read the signed training log."
    assert verified.finished_by == ctx.tech and verified.finish_note
    assert rev(ctx) == before + 1


def test_the_note_is_required_when_verified(ctx):
    done(ctx)
    with pytest.raises(ValidationError, match="What was checked"):
        verify_as(ctx, ctx.agent, note="  ")
    assert fresh(ctx.action).state == "done"


def test_verifying_records_its_event(ctx):
    done(ctx)
    verify_as(ctx, ctx.lead)
    found = event("capa_action.verified")
    assert found.actor == ctx.lead and found.before["state"] == "done"
    assert found.after["state"] == "verified"


def test_the_action_s_own_person_cannot_verify_even_as_the_owner(ctx):
    ctx.action = add(ctx, owner=ctx.agent)
    to_implementing_with(ctx)
    finish(ctx, actor=ctx.lead)
    with pytest.raises(ValidationError, match="your own action"):
        verify_as(ctx, ctx.agent)
    assert fresh(ctx.action).state == "done"
    assert verify_as(ctx, ctx.lead2).state == "verified"


def test_the_action_s_own_person_cannot_verify_even_as_a_supervisor(ctx):
    ctx.action = add(ctx, owner=ctx.lead)
    to_implementing_with(ctx)
    finish(ctx, actor=ctx.lead2)
    with pytest.raises(ValidationError, match="your own action"):
        verify_as(ctx, ctx.lead)
    assert verify_as(ctx, ctx.agent).state == "verified"


def test_whoever_marked_it_done_cannot_verify(ctx):
    to_implementing(ctx)
    finish(ctx, actor=ctx.agent)
    before = (audit_count(), row(ctx.capa), row(ctx.action))
    with pytest.raises(ValidationError, match="marked it done"):
        verify_as(ctx, ctx.agent)
    assert (audit_count(), row(ctx.capa), row(ctx.action)) == before
    assert verify_as(ctx, ctx.lead).state == "verified"


def test_a_supervisor_who_marked_it_done_cannot_verify_but_another_does(ctx):
    to_implementing(ctx)
    finish(ctx, actor=ctx.lead)
    with pytest.raises(ValidationError, match="marked it done"):
        verify_as(ctx, ctx.lead)
    assert verify_as(ctx, ctx.lead2).state == "verified"


@names("actor_name", ["tech", "helper"])
def test_technical_staff_who_are_not_the_owner_cannot_verify(ctx, actor_name):
    done(ctx)
    before = (audit_count(), row(ctx.capa), row(ctx.action))
    with pytest.raises(PermissionDenied):
        verify_as(ctx, getattr(ctx, actor_name))
    assert (audit_count(), row(ctx.capa), row(ctx.action)) == before


@names("state", ["planned", "open"])
def test_only_a_done_action_is_verified(ctx, state):
    if state == "planned":
        ctx.action = add(ctx)
    else:
        to_implementing(ctx)
    with pytest.raises(ValidationError, match="Only an action marked done"):
        verify_as(ctx, ctx.agent)


def test_a_verified_action_is_not_verified_again(ctx):
    done(ctx)
    verify_as(ctx, ctx.agent)
    with pytest.raises(ValidationError, match="Only an action marked done"):
        verify_as(ctx, ctx.lead)


def test_nothing_is_verified_on_a_closed_capa(ctx):
    to_checked_and_closed(ctx)
    with pytest.raises(ValidationError, match=CLOSED):
        verify_as(ctx, ctx.lead)


def test_a_stale_revision_is_refused(ctx):
    done(ctx)
    before = (audit_count(), row(ctx.capa), row(ctx.action))
    with pytest.raises(ValidationError, match=STALE):
        verify_as(ctx, ctx.agent, revision=rev(ctx) - 1)
    assert (audit_count(), row(ctx.capa), row(ctx.action)) == before


def test_not_verified_needs_a_reason(ctx):
    done(ctx)
    for note in ("", "   "):
        with pytest.raises(ValidationError) as caught:
            verify_as(ctx, ctx.agent, result="not_verified", note=note)
        assert "note" in caught.value.message_dict
    assert fresh(ctx.action).state == "done"
    assert events("capa_action.not_verified") == 0


def test_a_result_must_be_chosen(ctx):
    done(ctx)
    with pytest.raises(ValidationError) as caught:
        verify_as(ctx, ctx.agent, result="maybe")
    assert "result" in caught.value.message_dict


def test_not_verified_returns_the_action_to_open_and_its_person_finishes_it_again(ctx):
    done(ctx, note="Retraining held.")
    before = rev(ctx)
    returned = verify_as(ctx, ctx.lead, result="not_verified", note="The log has no signatures.")
    assert rev(ctx) == before + 1
    assert returned.state == CapaActionState.OPEN
    assert returned.finished_by is None and returned.finished_at is None
    assert returned.finish_note == ""
    assert returned.verified_by is None and returned.verified_at is None
    assert returned.returned_by == ctx.lead and returned.returned_at is not None
    assert returned.return_reason == "The log has no signatures."
    assert returned.returned_finish_note == "Retraining held."
    again = finish(ctx, note="Signatures added on the log.")
    assert again.state == "done" and again.finished_by == ctx.tech
    assert again.return_reason == "The log has no signatures."
    assert again.returned_finish_note == "Retraining held."
    assert verify_as(ctx, ctx.agent).state == "verified"


def test_not_verified_records_its_reason_in_the_event(ctx):
    done(ctx, note="Retraining held.")
    verify_as(ctx, ctx.agent, result="not_verified", note="The log has no signatures.")
    found = event("capa_action.not_verified")
    assert found.reason == "The log has no signatures." and found.actor == ctx.agent
    assert found.before["state"] == "done" and found.after["state"] == "open"


# ------------------------------------------------------------------------------ the database


def _verified_update(action, **extra):
    values = {
        "state": "verified",
        "verified_at": timezone.now(),
        "verification_note": "",
        **extra,
    }
    return CapaAction.objects.filter(pk=action.pk).update(**values)


@names("who", ["owner", "finisher"])
def test_the_database_refuses_a_verifier_who_is_the_person_or_the_finisher(ctx, who):
    done(ctx)
    action = fresh(ctx.action)
    bad = action.owner if who == "owner" else action.finished_by
    with pytest.raises(IntegrityError), transaction.atomic():
        _verified_update(action, verified_by=bad)
    assert fresh(action).state == "done"
    # The same update by someone else is what verifying writes.
    assert _verified_update(action, verified_by=ctx.lead) == 1


def test_the_database_refuses_a_finisher_who_verifies_as_a_supervisor(ctx):
    to_implementing(ctx)
    finish(ctx, actor=ctx.lead)
    with pytest.raises(IntegrityError), transaction.atomic():
        _verified_update(ctx.action, verified_by=ctx.lead)


def test_the_database_refuses_a_verification_without_who_or_when(ctx):
    done(ctx)
    with pytest.raises(IntegrityError), transaction.atomic():
        CapaAction.objects.filter(pk=ctx.action.pk).update(state="verified")


@names(
    "changes",
    [
        {"returned_at": "now"},
        {"returned_by": "lead"},
        {
            "returned_by": "lead",
            "returned_at": "now",
            "return_reason": "",
            "returned_finish_note": "x",
        },
        {
            "returned_by": "lead",
            "returned_at": "now",
            "return_reason": "  ",
            "returned_finish_note": "x",
        },
        {"returned_by": "lead", "returned_at": "now", "return_reason": "Missing signatures."},
        {
            "returned_by": "lead",
            "returned_at": "now",
            "return_reason": "Missing signatures.",
            "returned_finish_note": "  ",
        },
        {"return_reason": "Missing signatures."},
        {"returned_finish_note": "Retraining held."},
    ],
)
def test_the_database_wants_every_return_field_together(ctx, changes):
    done(ctx)
    lookup = {"now": timezone.now(), "lead": ctx.lead}
    values = {
        key: lookup.get(value, value) if isinstance(value, str) else value
        for key, value in changes.items()
    }
    with pytest.raises(IntegrityError), transaction.atomic():
        CapaAction.objects.filter(pk=ctx.action.pk).update(**values)


def test_the_database_accepts_complete_return_fields(ctx):
    done(ctx)
    assert (
        CapaAction.objects.filter(pk=ctx.action.pk).update(
            returned_by=ctx.lead,
            returned_at=timezone.now(),
            return_reason="Missing signatures.",
            returned_finish_note="Retraining held.",
        )
        == 1
    )


# ------------------------------------------------------------------------------ gating


def test_an_unverified_done_action_blocks_the_effectiveness_check(ctx):
    done(ctx)
    before = (audit_count(), row(ctx.capa))
    with pytest.raises(ValidationError, match="done actions are verified"):
        status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    assert (audit_count(), row(ctx.capa)) == before
    verify(ctx)
    assert status(ctx, CapaStatus.EFFECTIVENESS_CHECK).status == "effectiveness_check"


def test_a_plan_whose_remaining_actions_are_verified_is_sent_and_approved_again(ctx):
    to_implementing(ctx)
    finish(ctx)
    verify(ctx)  # action A, verified
    extra = add(ctx, description="Action B, never done.")
    capa_services.remove_action(
        actor=ctx.agent, capa=cur(ctx), expected_revision=rev(ctx), action=extra, reason="No."
    )
    assert cur(ctx).plan_changed is True
    assert submit(ctx).status == CapaStatus.PLAN_APPROVAL
    approved = approve(ctx)
    assert approved.status == CapaStatus.IMPLEMENTING and approved.plan_changed is False
    assert fresh(ctx.action).state == "verified"
    assert fresh(extra).state == "removed"
    assert status(ctx, CapaStatus.EFFECTIVENESS_CHECK).status == "effectiveness_check"


def test_an_unverified_done_action_blocks_closing_until_it_is_verified(ctx):
    to_checked(ctx)
    # An action back to "done": the state before verifying (the service never does this).
    CapaAction.objects.filter(pk=ctx.action.pk).update(
        state="done", verified_by=None, verified_at=None, verification_note=""
    )
    before = (audit_count(), row(ctx.capa))
    with pytest.raises(ValidationError, match="done actions that are not verified"):
        close(ctx)
    assert (audit_count(), row(ctx.capa)) == before
    verify(ctx)
    assert close(ctx).status == CapaStatus.CLOSED


def test_the_refusals_name_the_unverified_actions():
    capa = Capa(status=CapaStatus.IMPLEMENTING, plan_changed=False)
    assert capa_services.effectiveness_refusal(capa, 0, 1) == "Its done actions are verified first."
    assert capa_services.effectiveness_refusal(capa, 0, 0) == ""
    # Open actions are named before unverified ones.
    assert "open actions" in capa_services.effectiveness_refusal(capa, 1, 1)


# A CAPA that reached Effectiveness check before verification existed (round 1 finding 1).


def _checked_before_verification(c):
    """A CAPA in Effectiveness check with its check recorded while its action was done and not
    verified: a record from before verification existed, as it stands after 0005."""
    to_checked(c)
    CapaAction.objects.filter(pk=c.action.pk).update(
        state="done", verified_by=None, verified_at=None, verification_note=""
    )


def test_a_return_in_the_effectiveness_check_sends_the_capa_back_to_implementing(ctx):
    _checked_before_verification(ctx)
    before = rev(ctx)
    returned = verify_as(ctx, ctx.lead, result="not_verified", note="One shift was not covered.")
    assert returned.state == CapaActionState.OPEN
    capa = cur(ctx)
    assert capa.status == CapaStatus.IMPLEMENTING
    assert (capa.effectiveness, capa.effectiveness_note) == ("", "")
    assert (capa.effectiveness_checked_by, capa.effectiveness_checked_at) == (None, None)
    assert rev(ctx) == before + 1
    moved = AuditEvent.objects.get(
        action="capa.status_changed", reason=capa_services.BACK_TO_IMPLEMENTING
    )
    assert moved.actor == ctx.lead
    assert (moved.before["status"], moved.after["status"]) == (
        "effectiveness_check",
        "implementing",
    )
    assert (moved.before["effectiveness"], moved.after["effectiveness"]) == ("effective", "")
    assert event("capa_action.not_verified").reason == "One shift was not covered."


def test_the_reworked_action_is_verified_and_checked_again_before_closing(ctx):
    _checked_before_verification(ctx)
    verify_as(ctx, ctx.lead, result="not_verified", note="One shift was not covered.")
    with pytest.raises(ValidationError, match="Move it to Effectiveness check"):
        check(ctx)
    finish(ctx, note="Both shifts are covered now.")
    with pytest.raises(ValidationError, match="Move it to Effectiveness check first"):
        close(ctx)
    verify(ctx)
    status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    with pytest.raises(ValidationError, match="found it effective first"):
        close(ctx)
    check(ctx)
    assert close(ctx).status == CapaStatus.CLOSED


def test_verifying_in_the_effectiveness_check_keeps_its_check(ctx):
    _checked_before_verification(ctx)
    before = events("capa.status_changed")
    verify(ctx)
    capa = cur(ctx)
    assert capa.status == CapaStatus.EFFECTIVENESS_CHECK and capa.effectiveness == "effective"
    assert events("capa.status_changed") == before
    assert close(ctx).status == CapaStatus.CLOSED


def test_the_check_is_recorded_only_with_every_action_verified(ctx):
    to_effectiveness(ctx)
    CapaAction.objects.filter(pk=ctx.action.pk).update(
        state="done", verified_by=None, verified_at=None, verification_note=""
    )
    before = (audit_count(), row(ctx.capa))
    with pytest.raises(ValidationError, match="done actions are verified first"):
        check(ctx)
    assert (audit_count(), row(ctx.capa)) == before
    verify(ctx)
    assert check(ctx).effectiveness == "effective"


@names(
    "capa_status, unfinished, unverified, expected",
    [
        ("closed", 0, 0, capa_services.CLOSED),
        ("implementing", 0, 0, "Move it to Effectiveness check before recording the check."),
        (
            "effectiveness_check",
            1,
            1,
            "Finish its open actions first, or remove them from the plan.",
        ),
        ("effectiveness_check", 0, 1, "Its done actions are verified first."),
        ("effectiveness_check", 0, 0, ""),
    ],
)
def test_the_check_refusal_names_each_reason(capa_status, unfinished, unverified, expected):
    capa = Capa(status=capa_status)
    assert capa_services.check_refusal(capa, unfinished, unverified) == expected


# ------------------------------------------------------------------------------ more time: asking


def due(c):
    return fresh(c.action).due_on


def ask(c, actor=None, new_due_on=None, reason="The ribbon is on back order.", revision=None):
    return capa_services.ask_extension(
        actor=actor or c.tech,
        capa=cur(c),
        expected_revision=rev(c) if revision is None else revision,
        action=c.action,
        new_due_on=due(c) + timedelta(days=7) if new_due_on is None else new_due_on,
        reason=reason,
    )


def decide(
    c,
    extension,
    actor=None,
    decision="granted",
    note="The delivery delay warrants more time.",
    revision=None,
):
    return capa_services.decide_extension(
        actor=actor or c.lead,
        capa=cur(c),
        expected_revision=rev(c) if revision is None else revision,
        extension=extension,
        decision=decision,
        note=note,
    )


def stored(extension):
    return fresh(extension)


@names("actor_name", ["tech", "agent", "lead", "admin"])
def test_the_person_the_owner_or_a_supervisor_asks_for_more_time(ctx, actor_name):
    to_implementing(ctx)
    action_due, before = due(ctx), rev(ctx)
    actor = getattr(ctx, actor_name)
    extension = ask(ctx, actor=actor, reason="Waiting for the courier.")
    assert extension.state == "asked" and extension.asked_by == actor
    assert extension.due_on_before == action_due
    assert extension.new_due_on == action_due + timedelta(days=7)
    assert extension.reason == "Waiting for the courier."
    assert extension.decided_by is None and extension.decided_at is None
    assert due(ctx) == action_due  # nothing moves until it is granted
    assert rev(ctx) == before + 1
    found = event("capa_action.extension_asked")
    assert found.reason == "Waiting for the courier." and found.actor == actor


def test_other_staff_cannot_ask_for_more_time(ctx):
    to_implementing(ctx)
    before = (audit_count(), row(ctx.capa), row(ctx.action))
    with pytest.raises(PermissionDenied):
        ask(ctx, actor=ctx.helper)
    assert (audit_count(), row(ctx.capa), row(ctx.action)) == before
    assert not CapaActionExtension.objects.exists()


def test_more_time_is_not_asked_for_a_planned_action(ctx):
    ctx.action = add(ctx)
    with pytest.raises(ValidationError, match="open action"):
        ask(ctx, actor=ctx.agent)


def test_more_time_is_not_asked_for_a_done_action(ctx):
    done(ctx)
    with pytest.raises(ValidationError, match="open action"):
        ask(ctx, actor=ctx.agent)


def test_more_time_is_not_asked_for_a_removed_action(ctx):
    to_implementing(ctx)
    capa_services.remove_action(
        actor=ctx.agent,
        capa=cur(ctx),
        expected_revision=rev(ctx),
        action=ctx.action,
        reason="No longer needed.",
    )
    with pytest.raises(ValidationError, match="open action"):
        ask(ctx, actor=ctx.agent)


@names("days", [0, -1])
def test_the_new_date_is_after_the_due_date(ctx, days):
    to_implementing(ctx)
    with pytest.raises(ValidationError) as caught:
        ask(ctx, new_due_on=due(ctx) + timedelta(days=days))
    assert "after its due date" in caught.value.message_dict["new_due_on"][0]
    assert not CapaActionExtension.objects.exists()


def test_the_new_date_is_not_in_the_past(ctx):
    to_implementing(ctx)
    CapaAction.objects.filter(pk=ctx.action.pk).update(due_on=TODAY() - timedelta(days=10))
    with pytest.raises(ValidationError) as caught:
        ask(ctx, new_due_on=TODAY() - timedelta(days=5))
    assert "today or a later date" in caught.value.message_dict["new_due_on"][0]
    assert ask(ctx, new_due_on=TODAY()).new_due_on == TODAY()


def test_the_new_date_is_needed(ctx):
    to_implementing(ctx)
    with pytest.raises(ValidationError) as caught:
        capa_services.ask_extension(
            actor=ctx.tech,
            capa=cur(ctx),
            expected_revision=rev(ctx),
            action=ctx.action,
            new_due_on=None,
            reason="Why.",
        )
    assert "new_due_on" in caught.value.message_dict


@names("reason", ["", "   "])
def test_a_reason_is_needed_to_ask(ctx, reason):
    to_implementing(ctx)
    with pytest.raises(ValidationError) as caught:
        ask(ctx, reason=reason)
    assert "reason" in caught.value.message_dict
    assert not CapaActionExtension.objects.exists()


def test_only_one_request_waits_for_an_action(ctx):
    to_implementing(ctx)
    first = ask(ctx)
    before = (audit_count(), row(ctx.capa))
    with pytest.raises(ValidationError, match="already waiting"):
        ask(ctx, actor=ctx.agent)
    assert (audit_count(), row(ctx.capa)) == before
    decide(ctx, first, decision="refused", note="Not now.")
    assert ask(ctx, actor=ctx.agent).state == "asked"


def test_asking_refuses_a_stale_revision(ctx):
    to_implementing(ctx)
    with pytest.raises(ValidationError, match=STALE):
        ask(ctx, revision=rev(ctx) - 1)
    assert not CapaActionExtension.objects.exists()


def test_nothing_is_asked_on_a_closed_capa(ctx):
    to_checked_and_closed(ctx)
    with pytest.raises(ValidationError, match=CLOSED):
        ask(ctx, actor=ctx.lead)


# ------------------------------------------------------------------------------ more time: deciding


def test_a_supervisor_grants_more_time_and_the_due_date_moves(ctx):
    to_implementing(ctx)
    first_due = due(ctx)
    extension = ask(ctx)
    before = rev(ctx)
    granted = decide(ctx, extension, note="Fine.")
    assert granted.state == "granted" and granted.decided_by == ctx.lead
    assert granted.decided_at is not None and granted.decision_note == "Fine."
    assert due(ctx) == first_due + timedelta(days=7) == granted.new_due_on
    assert granted.due_on_before == first_due
    assert fresh(ctx.action).state == "open"
    assert rev(ctx) == before + 1
    found = event("capa_action.extension_granted")
    assert found.reason == "Fine." and found.actor == ctx.lead
    assert found.before["due_on"] == first_due.isoformat()
    assert found.after["due_on"] == granted.new_due_on.isoformat()


def test_granting_needs_a_note(ctx):
    to_implementing(ctx)
    extension = ask(ctx)
    with pytest.raises(ValidationError, match="reason"):
        decide(ctx, extension, note="")
    assert fresh(extension).state == "asked"


def test_refusing_needs_a_note_and_keeps_the_due_date(ctx):
    to_implementing(ctx)
    first_due = due(ctx)
    extension = ask(ctx)
    for note in ("", "  "):
        with pytest.raises(ValidationError) as caught:
            decide(ctx, extension, decision="refused", note=note)
        assert "note" in caught.value.message_dict
    assert stored(extension).state == "asked"
    refused = decide(ctx, extension, decision="refused", note="The date stands.")
    assert refused.state == "refused" and refused.decision_note == "The date stands."
    assert due(ctx) == first_due
    found = event("capa_action.extension_refused")
    assert found.reason == "The date stands." and found.actor == ctx.lead


def test_a_decision_must_be_chosen(ctx):
    to_implementing(ctx)
    extension = ask(ctx)
    with pytest.raises(ValidationError) as caught:
        decide(ctx, extension, decision="later")
    assert "decision" in caught.value.message_dict


def test_whoever_asked_cannot_decide_even_as_a_supervisor(ctx):
    to_implementing(ctx)
    extension = ask(ctx, actor=ctx.lead)
    before = (audit_count(), row(ctx.capa), row(extension))
    with pytest.raises(ValidationError, match="You asked for it"):
        decide(ctx, extension, actor=ctx.lead)
    assert (audit_count(), row(ctx.capa), row(extension)) == before
    assert decide(ctx, extension, actor=ctx.lead2).state == "granted"


def test_the_action_s_person_cannot_decide_even_as_a_supervisor(ctx):
    ctx.action = add(ctx, owner=ctx.lead)
    to_implementing_with(ctx)
    extension = ask(ctx, actor=ctx.agent)
    with pytest.raises(ValidationError, match="your own action"):
        decide(ctx, extension, actor=ctx.lead)
    assert decide(ctx, extension, actor=ctx.lead2).state == "granted"


@names("actor_name", ["agent", "tech", "helper"])
def test_only_a_supervisor_decides(ctx, actor_name):
    to_implementing(ctx)
    extension = ask(ctx, actor=ctx.tech)
    before = (audit_count(), row(ctx.capa), row(extension))
    with pytest.raises(PermissionDenied):
        decide(ctx, extension, actor=getattr(ctx, actor_name))
    assert (audit_count(), row(ctx.capa), row(extension)) == before


def _past_request(ctx):
    """A waiting request whose date has passed (the service never asks for one)."""
    to_implementing(ctx)
    old = TODAY() - timedelta(days=10)
    CapaAction.objects.filter(pk=ctx.action.pk).update(due_on=old)
    return CapaActionExtension.objects.create(
        action_id=ctx.action.pk,
        due_on_before=old,
        new_due_on=old + timedelta(days=5),
        reason="Asked long ago.",
        asked_by=ctx.tech,
    )


def test_granting_a_date_that_has_passed_is_refused_but_it_can_be_refused(ctx):
    extension = _past_request(ctx)
    before = (audit_count(), row(ctx.capa), row(ctx.action))
    with pytest.raises(ValidationError) as caught:
        decide(ctx, extension)
    assert "has passed" in caught.value.message_dict["decision"][0]
    assert (audit_count(), row(ctx.capa), row(ctx.action)) == before
    assert decide(ctx, extension, decision="refused", note="Ask again.").state == "refused"


def test_a_request_is_not_decided_twice(ctx):
    to_implementing(ctx)
    extension = ask(ctx)
    decide(ctx, extension)
    before = (audit_count(), row(ctx.capa), row(ctx.action))
    for decision in ("granted", "refused"):
        with pytest.raises(ValidationError, match="already decided"):
            decide(ctx, extension, actor=ctx.lead2, decision=decision, note="Again.")
    assert (audit_count(), row(ctx.capa), row(ctx.action)) == before


def test_deciding_refuses_a_stale_revision(ctx):
    to_implementing(ctx)
    extension = ask(ctx)
    with pytest.raises(ValidationError, match=STALE):
        decide(ctx, extension, revision=rev(ctx) - 1)
    assert stored(extension).state == "asked"


def test_nothing_is_decided_on_a_closed_capa(ctx):
    to_checked_and_closed(ctx)
    extension = CapaActionExtension.objects.create(
        action_id=ctx.action.pk,
        due_on_before=due(ctx),
        new_due_on=due(ctx) + timedelta(days=3),
        reason="Late request.",
        asked_by=ctx.tech,
    )
    with pytest.raises(ValidationError, match=CLOSED):
        decide(ctx, extension)


def test_a_request_of_another_capa_is_not_found(ctx, module_on):
    to_implementing(ctx)
    extension = ask(ctx)
    other = capa_services.raise_capa(
        actor=ctx.lead, title="Other", problem="Another problem.", origin="trend", owner=ctx.agent
    )
    with pytest.raises(Exception) as caught:
        capa_services.decide_extension(
            note="Allow time to complete the action.",
            actor=ctx.lead,
            capa=other,
            expected_revision=other.revision,
            extension=extension,
            decision="granted",
        )
    assert caught.type.__name__ == "Http404"


# ------------------------------------------------------------------------------ lapsing


def _lapsed(ctx, extension, actor, before_rev):
    lapsed = stored(extension)
    assert lapsed.state == "lapsed" and lapsed.decided_by == actor and lapsed.decided_at
    found = event("capa_action.extension_lapsed")
    assert found.actor == actor and found.before["extension"] == "asked"
    assert found.after["extension"] == "lapsed"
    assert rev(ctx) == before_rev + 1
    assert due(ctx) == extension.due_on_before  # a lapsed request never moves the date


def test_a_waiting_request_lapses_when_its_action_is_marked_done(ctx):
    to_implementing(ctx)
    extension = ask(ctx)
    before = rev(ctx)
    finish(ctx, actor=ctx.agent)
    _lapsed(ctx, extension, ctx.agent, before)
    assert events("capa_action.done") == 1


def test_a_waiting_request_lapses_when_its_action_is_changed(ctx):
    to_implementing(ctx)
    extension = ask(ctx)
    before = rev(ctx)
    action = fresh(ctx.action)
    capa_services.update_action(
        actor=ctx.lead,
        capa=cur(ctx),
        expected_revision=rev(ctx),
        action=action,
        kind="corrective",
        description="Retrain the whole receiving team.",
        owner=ctx.tech,
        due_on=action.due_on,
        done_when=action.done_when,
        reason="Wider scope.",
    )
    _lapsed(ctx, extension, ctx.lead, before)
    assert fresh(ctx.action).state == "planned"


def test_a_waiting_request_lapses_when_its_action_is_removed(ctx):
    to_implementing(ctx)
    extension = ask(ctx)
    before = rev(ctx)
    capa_services.remove_action(
        actor=ctx.agent,
        capa=cur(ctx),
        expected_revision=rev(ctx),
        action=ctx.action,
        reason="No longer needed.",
    )
    _lapsed(ctx, extension, ctx.agent, before)


def test_a_decided_request_does_not_lapse(ctx):
    to_implementing(ctx)
    extension = decide(ctx, ask(ctx))
    finish(ctx)
    assert stored(extension).state == "granted"
    assert events("capa_action.extension_lapsed") == 0


# ------------------------------------------------------------------------------ the trigger


def test_the_database_never_deletes_a_request(ctx):
    to_implementing(ctx)
    extension = ask(ctx)
    with pytest.raises(DatabaseError), transaction.atomic():
        CapaActionExtension.objects.filter(pk=extension.pk).delete()
    assert CapaActionExtension.objects.filter(pk=extension.pk).exists()


@names("state", ["granted", "refused", "lapsed"])
def test_the_database_never_changes_a_decided_request(ctx, state):
    to_implementing(ctx)
    extension = ask(ctx)
    if state == "lapsed":
        finish(ctx, actor=ctx.agent)
    else:
        decide(ctx, extension, decision=state, note="Noted.")
    for changes in ({"decision_note": "Rewritten."}, {"state": "asked"}, {"reason": "Other."}):
        with pytest.raises(DatabaseError), transaction.atomic():
            CapaActionExtension.objects.filter(pk=extension.pk).update(**changes)
    assert stored(extension).state == state


@names(
    "changes",
    [
        {"reason": "A different reason."},
        {"new_due_on": "later"},
        {"asked_by": "lead"},
        {"due_on_before": "earlier"},
    ],
)
def test_the_database_never_changes_what_was_asked(ctx, changes):
    to_implementing(ctx)
    extension = ask(ctx)
    lookup = {
        "later": extension.new_due_on + timedelta(days=30),
        "earlier": extension.due_on_before - timedelta(days=1),
        "lead": ctx.lead,
    }
    values = {key: lookup.get(value, value) for key, value in changes.items()}
    with pytest.raises(DatabaseError), transaction.atomic():
        CapaActionExtension.objects.filter(pk=extension.pk).update(**values)
    assert row(extension) == row(stored(extension))


def test_the_database_refuses_a_decision_that_also_changes_what_was_asked(ctx):
    to_implementing(ctx)
    extension = ask(ctx)
    with pytest.raises(DatabaseError), transaction.atomic():
        CapaActionExtension.objects.filter(pk=extension.pk).update(
            state="granted",
            decided_by=ctx.lead,
            decided_at=timezone.now(),
            new_due_on=extension.new_due_on + timedelta(days=30),
        )
    assert stored(extension).state == "asked"


def test_the_database_accepts_a_decision_written_alone(ctx):
    to_implementing(ctx)
    extension = ask(ctx)
    updated = CapaActionExtension.objects.filter(pk=extension.pk).update(
        state="granted", decided_by=ctx.lead, decided_at=timezone.now()
    )
    assert updated == 1 and stored(extension).state == "granted"


def test_the_database_refuses_a_grant_by_whoever_asked(ctx):
    to_implementing(ctx)
    extension = ask(ctx, actor=ctx.lead)
    with pytest.raises(IntegrityError), transaction.atomic():
        CapaActionExtension.objects.filter(pk=extension.pk).update(
            state="granted", decided_by=ctx.lead, decided_at=timezone.now()
        )


# ------------------------------------------------------------------------------ the pages


def url(name, c, *more):
    return reverse(f"nonconformance:{name}", args=[c.capa.pk, *more])


def text(response):
    return response.content.decode()


def main(response):
    page = text(response)
    return page[page.index("<main") : page.index("</main>")]


def test_the_verify_page_shows_the_action_and_saves_the_verification(client, ctx):
    done(ctx)
    client.force_login(ctx.agent)
    address = url("capa-action-verify", ctx, ctx.action.pk)
    response = client.get(address)
    assert response.status_code == 200
    assert "Retrain the receiving bench." in main(response)
    from nonconformance.tests.conftest import PASSWORD

    fields = {field.name: field.value() for field in response.context["form"].hidden_fields()}
    fields.update(confirm_username=ctx.agent.username, confirm_password=PASSWORD)
    blank = client.post(address, {**fields, "result": "not_verified"})
    assert blank.status_code == 200 and fresh(ctx.action).state == "done"
    response = client.post(address, {**fields, "result": "verified", "note": "Seen."})
    assert response.status_code == 302 and response["Location"] == url("capa-detail", ctx)
    assert fresh(ctx.action).state == "verified"


def test_the_extend_page_shows_the_action_and_saves_the_request(client, ctx):
    to_implementing(ctx)
    client.force_login(ctx.tech)
    address = url("capa-action-extend", ctx, ctx.action.pk)
    response = client.get(address)
    assert response.status_code == 200
    assert "Retrain the receiving bench." in main(response)
    new = (due(ctx) + timedelta(days=5)).isoformat()
    response = client.post(
        address,
        {"expected_revision": rev(ctx), "new_due_on": new, "reason": "Waiting for the ribbon."},
    )
    assert response.status_code == 302
    assert CapaActionExtension.objects.get().reason == "Waiting for the ribbon."


def test_the_decide_page_shows_the_action_and_saves_the_decision(client, ctx):
    to_implementing(ctx)
    extension = ask(ctx)
    client.force_login(ctx.lead)
    address = url("capa-extension-decide", ctx, extension.pk)
    response = client.get(address)
    assert response.status_code == 200
    assert "Retrain the receiving bench." in main(response)
    refused = client.post(address, {"expected_revision": rev(ctx), "decision": "refused"})
    assert refused.status_code == 200 and stored(extension).state == "asked"
    response = client.post(
        address,
        {"expected_revision": rev(ctx), "decision": "granted", "note": "Allow delivery time."},
    )
    assert response.status_code == 302 and stored(extension).state == "granted"


@names("who", ["tech", "helper"])
def test_the_verify_page_is_forbidden_to_staff_who_may_not_verify(client, ctx, who):
    done(ctx)
    client.force_login(getattr(ctx, who))
    assert client.get(url("capa-action-verify", ctx, ctx.action.pk)).status_code == 403


def test_the_extend_page_is_forbidden_to_staff_who_may_not_ask(client, ctx):
    to_implementing(ctx)
    client.force_login(ctx.helper)
    assert client.get(url("capa-action-extend", ctx, ctx.action.pk)).status_code == 403


@names("who", ["agent", "tech", "helper"])
def test_the_decide_page_is_forbidden_to_everyone_but_a_supervisor(client, ctx, who):
    to_implementing(ctx)
    extension = ask(ctx)
    client.force_login(getattr(ctx, who))
    assert client.get(url("capa-extension-decide", ctx, extension.pk)).status_code == 403


def test_the_effectiveness_check_waits_on_the_page_for_verified_actions(client, ctx):
    to_effectiveness(ctx)
    CapaAction.objects.filter(pk=ctx.action.pk).update(
        state="done", verified_by=None, verified_at=None, verification_note=""
    )
    client.force_login(ctx.agent)
    page = main(client.get(url("capa-detail", ctx)))
    assert "Record effectiveness: Its done actions are verified first." in page
    assert url("capa-effectiveness", ctx) not in page
    response = client.get(url("capa-effectiveness", ctx), follow=True)
    assert response.redirect_chain[-1][0] == url("capa-detail", ctx)
    assert "Its done actions are verified first." in text(response)
    verify(ctx)
    page = main(client.get(url("capa-detail", ctx)))
    assert url("capa-effectiveness", ctx) in page
    assert "Record effectiveness: Its done actions" not in page


@names("in_check", [False, True])
def test_the_verify_page_says_when_a_return_moves_the_capa_back(client, ctx, in_check):
    if in_check:
        _checked_before_verification(ctx)
    else:
        done(ctx)
    client.force_login(ctx.agent)
    page = main(client.get(url("capa-action-verify", ctx, ctx.action.pk)))
    assert ("Not verified also moves the CAPA back to Implementing" in page) is in_check


def _plan(response):
    return main(response).split('aria-labelledby="plan-heading"', 1)[1].split("</table>", 1)[0]


def test_the_action_s_own_person_gets_buttons_that_open_without_script(client, ctx):
    """Round 1 finding 2: a menu needs script; the action's person has at most two controls."""
    to_implementing(ctx)
    client.force_login(ctx.tech)
    plan = _plan(client.get(url("capa-detail", ctx)))
    assert "dropdown-toggle" not in plan
    for name, label in (
        ("capa-action-done", "Mark done"),
        ("capa-action-extend", "Ask for more time"),
    ):
        address = url(name, ctx, ctx.action.pk)
        assert f'<a class="btn btn-sm btn-outline-secondary" href="{address}">{label}</a>' in plan
    client.force_login(ctx.agent)
    assert "dropdown-toggle" in _plan(client.get(url("capa-detail", ctx)))


def test_a_page_the_state_does_not_offer_returns_to_the_capa_with_the_reason(client, ctx):
    to_implementing(ctx)
    client.force_login(ctx.agent)
    response = client.get(url("capa-action-verify", ctx, ctx.action.pk), follow=True)
    assert response.redirect_chain[-1][0] == url("capa-detail", ctx)
    assert "Only an action marked done" in text(response)


def _links(response, c, extension=None):
    """Which of the three controls the CAPA page offers: the addresses it holds."""
    page = main(response)
    found = set()
    if url("capa-action-verify", c, c.action.pk) in page:
        found.add("verify")
    if url("capa-action-extend", c, c.action.pk) in page:
        found.add("extend")
    if extension and url("capa-extension-decide", c, extension.pk) in page:
        found.add("decide")
    return found


@names(
    "who, expected",
    [
        ("agent", {"verify"}),
        ("lead", {"verify"}),
        ("tech", set()),
        ("helper", set()),
    ],
)
def test_verify_is_offered_on_a_done_action_only_to_whom_it_applies(client, ctx, who, expected):
    done(ctx)
    client.force_login(getattr(ctx, who))
    response = client.get(url("capa-detail", ctx))
    assert _links(response, ctx) == expected
    if "verify" in expected:
        assert "Verify" in main(response)


def test_verify_is_not_offered_to_whoever_marked_it_done(client, ctx):
    to_implementing(ctx)
    finish(ctx, actor=ctx.lead)
    for who, offered in ((ctx.lead, False), (ctx.lead2, True), (ctx.agent, True)):
        client.force_login(who)
        assert ("verify" in _links(client.get(url("capa-detail", ctx)), ctx)) is offered


@names(
    "who, expected",
    [("tech", {"extend"}), ("agent", {"extend"}), ("lead", {"extend"}), ("helper", set())],
)
def test_more_time_is_offered_on_an_open_action_only_to_whom_it_applies(client, ctx, who, expected):
    to_implementing(ctx)
    client.force_login(getattr(ctx, who))
    response = client.get(url("capa-detail", ctx))
    assert _links(response, ctx) == expected
    if expected:
        assert "Ask for more time" in main(response)


@names(
    "who, expected",
    [("lead", False), ("lead2", True), ("admin", True), ("agent", False), ("tech", False)],
)
def test_deciding_is_offered_to_a_supervisor_who_did_not_ask(client, ctx, who, expected):
    to_implementing(ctx)
    extension = ask(ctx, actor=ctx.lead)
    client.force_login(getattr(ctx, who))
    response = client.get(url("capa-detail", ctx))
    assert ("decide" in _links(response, ctx, extension)) is expected
    assert ("Decide on more time" in main(response)) is expected


def test_a_waiting_request_takes_the_place_of_asking_again(client, ctx):
    to_implementing(ctx)
    ask(ctx)
    client.force_login(ctx.tech)
    assert "extend" not in _links(client.get(url("capa-detail", ctx)), ctx)


def test_the_more_time_panel_lists_every_request(client, ctx):
    to_implementing(ctx)
    decide(ctx, ask(ctx, reason="First, the courier."), note="Granted for the courier.")
    ask(ctx, actor=ctx.agent, reason="Second, the ribbon.")
    client.force_login(ctx.lead)
    response = client.get(url("capa-detail", ctx))
    assert_counted_panel(response, "extensions-heading", "More time", 2)
    page = main(response)
    for expected in ("First, the courier.", "Second, the ribbon.", "Granted for the courier."):
        assert expected in page
    assert "Waiting for a decision" in page and "Granted" in page


def test_the_more_time_panel_is_empty_without_requests(client, ctx):
    to_implementing(ctx)
    client.force_login(ctx.lead)
    response = client.get(url("capa-detail", ctx))
    assert_counted_panel(response, "extensions-heading", "More time", 0)
    assert "No requests for more time" in main(response)


def _three_actions(c):
    """Approved plan with three actions: a done one, one with a waiting request, a plain one."""
    investigate(c)
    c.first = add(c, description="First action: done.")
    c.second = add(c, description="Second action: more time asked.")
    c.third = add(c, description="Third action: plain.")
    submit(c)
    approve(c)
    c.action = c.first
    finish(c)
    c.action = c.second
    ask(c)


def _listed(response):
    return sorted(action.description for action in response.context["page_obj"])


def test_the_actions_list_shows_the_actions_to_verify_and_with_more_time_asked(client, ctx):
    _three_actions(ctx)
    client.force_login(ctx.lead)
    address = reverse("nonconformance:capa-action-list")
    assert _listed(client.get(address, {"show": "verify"})) == ["First action: done."]
    assert _listed(client.get(address, {"show": "extension"})) == [
        "Second action: more time asked."
    ]
    response = client.get(address, {"show": "extension"})
    assert "More time asked" in main(response)
    everything = client.get(address, {"show": "any"})
    assert len(everything.context["page_obj"]) == 3


def test_a_done_action_of_a_closed_capa_is_not_listed_to_verify(client, ctx):
    done(ctx)
    client.force_login(ctx.lead)
    address = reverse("nonconformance:capa-action-list")
    assert len(client.get(address, {"show": "verify"}).context["page_obj"]) == 1
    # Closed directly in the database, as an upgraded database holds one: done, never verified.
    Capa.objects.filter(pk=ctx.capa.pk).update(
        status=CapaStatus.CLOSED,
        closed_by=ctx.lead2,
        closed_at=timezone.now(),
        closure_note="Closed before verification existed.",
    )
    assert fresh(ctx.action).state == "done"
    assert len(client.get(address, {"show": "verify"}).context["page_obj"]) == 0
    assert len(client.get(address, {"show": "any"}).context["page_obj"]) == 1


def test_the_mark_done_form_shows_why_a_returned_action_came_back(client, ctx):
    done(ctx, note="Retraining held on the first day.")
    verify_as(ctx, ctx.lead, result="not_verified", note="The training log has no signatures.")
    client.force_login(ctx.tech)
    page = main(client.get(url("capa-action-done", ctx, ctx.action.pk)))
    assert "Not verified" in page
    assert "The training log has no signatures." in page
    assert "What was done before it was returned" in page
    assert "Retraining held on the first day." in page
    detail = main(client.get(url("capa-detail", ctx)))
    assert "Done before it was returned:" in detail
    assert "Retraining held on the first day." in detail


def test_the_mark_done_form_of_an_action_never_returned_shows_no_return(client, ctx):
    to_implementing(ctx)
    client.force_login(ctx.tech)
    page = main(client.get(url("capa-action-done", ctx, ctx.action.pk)))
    assert "What was done before it was returned" not in page


# ------------------------------------------------------------------------------ the history


def test_the_history_names_each_change_and_keeps_extension_reasons_out_of_its_values(client, ctx):
    to_implementing(ctx)
    reason = "Because the unmistakable ribbon is on back order."
    first = ask(ctx, reason=reason)
    decide(ctx, first, note="Granted, noted.")
    second = ask(ctx, actor=ctx.agent, reason="Another unmistakable reason.")
    decide(ctx, second, actor=ctx.lead2, decision="refused", note="Enough time already.")
    third = ask(ctx, actor=ctx.agent, reason="A third request, which lapses.")
    finish(ctx, actor=ctx.agent)
    verify_as(ctx, ctx.lead, result="not_verified", note="Missing the log.")
    finish(ctx, actor=ctx.agent)
    verify_as(ctx, ctx.lead)
    assert stored(third).state == "lapsed"

    client.force_login(ctx.lead)
    response = client.get(url("capa-detail", ctx))
    items = response.context["history"]
    titles = [item["title"] for item in items]
    for expected in (
        "More time asked for",
        "More time granted",
        "More time refused",
        "Request for more time lapsed",
        "Action verified",
        "Action not verified: returned to its person",
    ):
        assert expected in titles, titles
    by_title = {item["title"]: item for item in items}
    asked = by_title["More time asked for"]
    assert asked["reason"] in (
        reason,
        "Another unmistakable reason.",
        "A third request, which lapses.",
    )
    for item in items:
        if item["title"].startswith(("More time", "Request for more time")):
            shown = str(item["changes"]) + item["detail"]
            for secret in (reason, "unmistakable", "which lapses"):
                assert secret not in shown
    granted = by_title["More time granted"]
    assert granted["reason"] == "Granted, noted."
    assert by_title["Action not verified: returned to its person"]["reason"] == "Missing the log."


# ------------------------------------------------------------------------------ the seed


def test_the_seed_verifies_one_action_grants_one_extension_and_leaves_one_waiting(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    # The courier CAPA is the first the seed opens: CAPA-000001 on a new database (the test
    # database's sequence has run on, so find it by its extensions).
    capa = CapaActionExtension.objects.first().action.capa
    assert (
        capa.number == f"CAPA-{capa.pk:06d}" and Capa.objects.count() == 4
    )  # the recurrence story and the plan awaiting approval add two
    assert capa.pk == Capa.objects.order_by("pk").first().pk
    actions = {a.description: a for a in capa.actions.order_by("pk")}
    states = [a.state for a in actions.values()]
    assert states.count("verified") == 1 and len(states) == 3
    verified = next(a for a in actions.values() if a.state == "verified")
    assert verified.verified_by_id not in (verified.owner_id, verified.finished_by_id)
    extensions = list(CapaActionExtension.objects.filter(action__capa=capa))
    assert sorted(e.state for e in extensions) == ["asked", "granted"]
    granted = next(e for e in extensions if e.state == "granted")
    assert granted.action.due_on == granted.new_due_on
    waiting = next(e for e in extensions if e.state == "asked")
    assert waiting.action.state == "open"
    # the recurrence story's CAPA verified its one action too (the rest are the courier's)
    assert events("capa_action.verified") == 2
    assert events("capa_action.extension_asked") == 2
    assert events("capa_action.extension_granted") == 1


# ------------------------------------------------------------------------------ helpers


def to_implementing_with(c):
    """Send and approve the plan as it stands, keeping `c.action` (added by the test)."""
    investigate(c)
    submit(c)
    approve(c)
    c.action = fresh(c.action)


def to_checked_and_closed(c):
    to_checked(c)
    close(c)


def test_decision_filters_exclude_my_own_actions_and_decisions(client, ctx):
    ctx.action = add(ctx, owner=ctx.lead)
    to_implementing_with(ctx)
    request = ask(ctx, actor=ctx.lead2)

    def count(user, show):
        client.force_login(user)
        listing = client.get(reverse("nonconformance:capa-action-list"), {"show": show})
        assert not listing.context["filter_form"].errors
        return listing.context["page_obj"].paginator.count

    assert count(ctx.agent, "extension") == 1
    assert count(ctx.admin, "decide-mine") == 1
    for user in (ctx.lead, ctx.lead2, ctx.agent):
        assert count(user, "decide-mine") == 0
    decide(ctx, request, actor=ctx.admin)
    finish(ctx, actor=ctx.lead2)
    assert count(ctx.helper, "verify") == 1
    assert count(ctx.admin, "verify-mine") == count(ctx.agent, "verify-mine") == 1
    for user in (ctx.lead, ctx.lead2, ctx.helper):
        assert count(user, "verify-mine") == 0
