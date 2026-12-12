"""The planned effectiveness check of a CAPA: planning it and changing it, the refusals to send or
approve a plan without it, the day from which it can be recorded, a check found not effective
(which returns the CAPA to Implementing and is kept as a row), the facts a closing signs, the pages
that show it, migration 0008 and the demonstration data. All data is synthetic."""

from datetime import datetime, time, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent, LabModule, SignOffMeaning
from core.modules import ModuleOff
from nonconformance import capa_selectors, capa_services
from nonconformance.models import (
    Capa,
    CapaCheck,
    CapaClosing,
    CapaEffectiveness,
    CapaStatus,
    PlanApproval,
)
from nonconformance.tests.conftest import CHECK_WHAT
from nonconformance.tests.test_capa_services import (
    CLOSED,
    STALE,
    TODAY,
    add,
    approve,
    check,
    close,
    cur,
    finish,
    investigate,
    rev,
    status,
    submit,
    to_checked,
    to_effectiveness,
    to_implementing,
    verify,
)
from nonconformance.tests.test_capa_services import ctx as ctx
from nonconformance.tests.test_capa_services import helper as helper

pytestmark = pytest.mark.django_db

names = pytest.mark.parametrize
LATER = "A longer period of sample labels, read against the receiving list."
REASON = "The first check was too short."


def tomorrow():
    return TODAY() + timedelta(days=1)


def plan(
    c, actor=None, what=CHECK_WHAT, day=None, reason="Confirm the changes hold.", revision=None
):
    return capa_services.plan_check(
        actor=actor or c.agent,
        capa=cur(c),
        expected_revision=rev(c) if revision is None else revision,
        check_plan=what,
        check_from=day or TODAY(),
        reason=reason,
    )


def fresh_capa(c):
    return Capa.objects.get(pk=c.capa.pk)


def on_day(monkeypatch, day):
    """The laboratory's date as `day` for the services, and the clock at noon of that day in the
    laboratory's time zone, moving on from there, so a check recorded then is stored on that day
    whatever the offset (daylight saving included; a stored time is still read as stored)."""
    real, real_now = timezone.localdate, timezone.now
    started = real_now()
    noon = timezone.make_aware(datetime.combine(day, time(12)))

    def localdate(value=None):
        return real(value) if value is not None else day

    monkeypatch.setattr(timezone, "localdate", localdate)
    monkeypatch.setattr(timezone, "now", lambda: noon + (real_now() - started))


def events_of(action):
    return AuditEvent.objects.filter(action=action).order_by("occurred_at", "id")


def fail_first_check(c):
    """The CAPA in Effectiveness check, checked today and found not effective: back in
    Implementing with its plan approved as revision 1."""
    to_effectiveness(c)
    return check(c, "not_effective", "Errors continued.")


def second_round(c, monkeypatch):
    """A first check not effective, a new revision planning a later check, and that check
    effective (made the day after, which is when it can be done)."""
    fail_first_check(c)
    plan(c, what=LATER, day=tomorrow(), reason=REASON)
    submit(c)
    approve(c)
    status(c, CapaStatus.EFFECTIVENESS_CHECK)
    on_day(monkeypatch, tomorrow())
    return check(c, "effective", "No mislabelled tubes in six weeks.")


# ------------------------------------------------------------------------------ planning it


@names("who", ["agent", "lead", "admin"])
def test_the_owner_and_a_supervisor_plan_the_check(ctx, who):
    capa = plan(ctx, actor=getattr(ctx, who), day=tomorrow())
    assert capa.check_plan == CHECK_WHAT and capa.check_from == tomorrow()
    assert fresh_capa(ctx).check_from == tomorrow()


@names("who", ["tech", "helper", "no_role", "portal"])
def test_nobody_else_plans_the_check(ctx, who):
    # tech is the person of an action but does not work the CAPA.
    investigate(ctx)
    ctx.action = add(ctx)
    actor = getattr(ctx, who)
    before = (AuditEvent.objects.count(), rev(ctx))
    with pytest.raises(PermissionDenied):
        plan(ctx, actor=actor)
    assert (AuditEvent.objects.count(), rev(ctx)) == before
    assert not fresh_capa(ctx).check_plan


def test_the_actions_person_who_does_not_work_the_capa_may_not_plan_it(ctx):
    ctx.action = add(ctx, owner=ctx.tech)
    with pytest.raises(PermissionDenied):
        plan(ctx, actor=ctx.tech)


@names("status_name", ["plan_approval", "effectiveness_check", "closed"])
def test_the_check_is_not_planned_while_the_plan_cannot_change(ctx, status_name):
    if status_name == "plan_approval":
        investigate(ctx)
        ctx.action = add(ctx)
        submit(ctx)
    elif status_name == "effectiveness_check":
        to_effectiveness(ctx)
    else:
        to_checked(ctx)
        close(ctx)
    before = fresh_capa(ctx)
    with pytest.raises(ValidationError, match=CLOSED if status_name == "closed" else "."):
        plan(ctx, what=LATER, day=tomorrow(), reason=REASON)
    after = fresh_capa(ctx)
    assert (after.check_plan, after.check_from, after.revision) == (
        before.check_plan,
        before.check_from,
        before.revision,
    )


def test_a_past_day_is_refused_only_when_it_changes(ctx):
    with pytest.raises(ValidationError) as caught:
        plan(ctx, day=TODAY() - timedelta(days=1))
    assert "check_from" in caught.value.message_dict
    plan(ctx, day=TODAY())
    # A day already past may stay as it is while the text changes, but not become another past day.
    Capa.objects.filter(pk=ctx.capa.pk).update(check_from=TODAY() - timedelta(days=5))
    plan(ctx, what=LATER, day=TODAY() - timedelta(days=5))
    with pytest.raises(ValidationError) as caught:
        plan(ctx, what=CHECK_WHAT, day=TODAY() - timedelta(days=4))
    assert "check_from" in caught.value.message_dict


@names("what", ["", "   "])
def test_what_will_be_checked_is_required(ctx, what):
    with pytest.raises(ValidationError) as caught:
        plan(ctx, what=what)
    assert "check_plan" in caught.value.message_dict


def test_the_day_is_required(ctx):
    with pytest.raises(ValidationError) as caught:
        capa_services.plan_check(
            reason="Confirm the planned actions will work.",
            actor=ctx.agent,
            capa=cur(ctx),
            expected_revision=rev(ctx),
            check_plan=CHECK_WHAT,
            check_from=None,
        )
    assert "check_from" in caught.value.message_dict


def test_a_day_not_after_a_failed_check_is_refused(ctx):
    fail_first_check(ctx)
    for day in (TODAY(), TODAY() - timedelta(days=1)):
        with pytest.raises(ValidationError) as caught:
            plan(ctx, what=LATER, day=day, reason=REASON)
        assert "check_from" in caught.value.message_dict
    assert plan(ctx, what=LATER, day=tomorrow(), reason=REASON).check_from == tomorrow()


def test_a_reason_is_required_before_and_after_an_approved_revision(ctx):
    with pytest.raises(ValidationError, match="reason"):
        plan(ctx, reason="")
    plan(ctx)
    plan(ctx, what=LATER)
    to_implementing(ctx)
    with pytest.raises(ValidationError) as caught:
        plan(ctx, what="Another sample of labels.", reason="")
    assert "reason" in caught.value.message_dict
    assert plan(ctx, what="Another sample of labels.", reason=REASON).plan_changed


def test_an_unchanged_check_is_refused(ctx):
    plan(ctx, day=tomorrow())
    with pytest.raises(ValidationError, match="Change at least one detail before saving."):
        plan(ctx, day=tomorrow())
    to_implementing(ctx)
    with pytest.raises(ValidationError, match="Change at least one detail before saving."):
        plan(ctx, day=tomorrow(), reason=REASON)


def test_the_plan_changes_only_once_the_plan_has_an_approved_revision(ctx):
    capa = plan(ctx)
    assert not capa.plan_changed and capa.approved_revision == 0
    to_implementing(ctx)
    assert not fresh_capa(ctx).plan_changed
    capa = plan(ctx, what=LATER, reason=REASON)
    assert capa.plan_changed and capa.approved_revision == 1
    assert fresh_capa(ctx).plan_changed


def test_planning_advances_the_revision_and_writes_the_audit_event(ctx):
    before = rev(ctx)
    capa = plan(ctx, day=tomorrow())
    assert capa.revision == before + 1 == rev(ctx)
    event = events_of("capa.check_planned").get()
    assert event.actor == ctx.agent and event.object_id == str(ctx.capa.pk)
    assert event.before["check_plan"] == "" and event.before["check_from"] in ("", None)
    assert event.after["check_plan"] == CHECK_WHAT
    assert event.after["check_from"] == tomorrow().isoformat()


def test_the_audit_event_of_a_change_carries_the_reason_and_both_sides(ctx):
    to_implementing(ctx)
    plan(ctx, what=LATER, day=tomorrow(), reason=REASON)
    event = events_of("capa.check_planned").last()
    assert event.before["check_plan"] == CHECK_WHAT and event.after["check_plan"] == LATER
    assert event.reason == REASON


def test_a_stale_revision_is_refused(ctx):
    drawn = rev(ctx)
    investigate(ctx)
    with pytest.raises(ValidationError, match=STALE):
        plan(ctx, revision=drawn)
    assert not fresh_capa(ctx).check_plan
    assert not events_of("capa.check_planned").exists()


# ------------------------------------------------------------------------------ the pages


def reach(client, who, c, method="get", **data):
    client.force_login(who) if who is not None else client.logout()
    url = reverse("nonconformance:capa-check-plan", args=[c.capa.pk])
    return getattr(client, method)(url, data)


def test_the_form_is_for_those_who_work_the_capa(client, ctx):
    working = {"agent": 200, "lead": 200, "admin": 200, "tech": 403, "no_role": 403, "portal": 403}
    for name, code in working.items():
        assert reach(client, getattr(ctx, name), ctx).status_code == code, name
        response = reach(
            client,
            getattr(ctx, name),
            ctx,
            "post",
            expected_revision=rev(ctx),
            check_plan=CHECK_WHAT,
            check_from=TODAY().isoformat(),
            reason="Confirm the controls work.",
        )
        assert response.status_code in ((302,) if code == 200 else (code,)), name
        Capa.objects.filter(pk=ctx.capa.pk).update(check_plan="", check_from=None)


def test_an_anonymous_visitor_is_sent_to_sign_in(client, ctx):
    response = reach(client, None, ctx)
    assert response.status_code == 302 and "/accounts/login" in response["Location"]
    response = reach(client, None, ctx, "post", check_plan=CHECK_WHAT)
    assert response.status_code == 302 and "/accounts/login" in response["Location"]
    assert not fresh_capa(ctx).check_plan


def test_with_the_module_off_the_form_does_not_exist(client, ctx):
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    for who in (ctx.lead, ctx.agent, ctx.portal):
        assert reach(client, who, ctx).status_code == 404
        assert reach(client, who, ctx, "post", check_plan=CHECK_WHAT).status_code == 404


def test_the_service_is_refused_with_the_module_off(ctx):
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    with pytest.raises((ModuleOff, Http404)):
        plan(ctx)


def test_the_form_plans_the_check_and_the_page_shows_it(client, ctx):
    response = reach(
        client,
        ctx.agent,
        ctx,
        "post",
        expected_revision=rev(ctx),
        check_plan=CHECK_WHAT,
        check_from=tomorrow().isoformat(),
        reason="Allow time for the changes.",
    )
    assert response.status_code == 302
    page = client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk])).content.decode()
    assert CHECK_WHAT in page and tomorrow().isoformat() in page and "(not yet)" in page
    assert "Change planned check" in page and "What will be checked" in page


def test_the_form_asks_for_a_reason_even_before_a_revision_is_approved(client, ctx):
    client.force_login(ctx.agent)
    url = reverse("nonconformance:capa-check-plan", args=[ctx.capa.pk])
    assert client.get(url).context["form"].fields["reason"].required
    to_implementing(ctx)
    assert "reason" in client.get(url).context["form"].fields


# ------------------------------------------------------------------------------ sending, approving


def test_a_plan_is_not_sent_without_its_check(ctx):
    investigate(ctx)
    ctx.action = add(ctx)
    before = AuditEvent.objects.count()
    with pytest.raises(ValidationError, match="Plan the effectiveness check first"):
        capa_services.submit_plan(
            note="The proposed plan is ready for review.",
            actor=ctx.agent,
            capa=cur(ctx),
            expected_revision=rev(ctx),
        )
    assert cur(ctx).status == CapaStatus.OPEN and AuditEvent.objects.count() == before
    assert capa_services.submit_refusal(cur(ctx), 1) == capa_services.CHECK_NOT_PLANNED
    plan(ctx)
    assert capa_services.submit_refusal(cur(ctx), 1) == ""
    assert submit(ctx).status == CapaStatus.PLAN_APPROVAL


def test_the_page_offers_to_plan_the_check_when_that_is_all_the_plan_lacks(client, ctx):
    investigate(ctx)
    ctx.action = add(ctx)
    client.force_login(ctx.agent)
    page = client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk])).content.decode()
    assert "Plan effectiveness check" in page
    assert reverse("nonconformance:capa-check-plan", args=[ctx.capa.pk]) in page


def test_a_plan_found_not_effective_is_not_sent_until_the_check_is_later(ctx):
    fail_first_check(ctx)
    with pytest.raises(ValidationError, match="later day"):
        submit(ctx)
    # A change of the text alone would keep the day, which is not later: refused as planned, and
    # the plan is still not sent.
    with pytest.raises(ValidationError, match="Choose a day after"):
        plan(ctx, what=LATER, day=cur(ctx).check_from, reason=REASON)
    with pytest.raises(ValidationError, match="later day"):
        submit(ctx)
    # A later day lets it go.
    plan(ctx, what=LATER, day=tomorrow(), reason=REASON)
    assert submit(ctx).status == CapaStatus.PLAN_APPROVAL


def test_a_plan_found_not_effective_is_not_approved_until_the_check_is_later(ctx):
    fail_first_check(ctx)
    Capa.objects.filter(pk=ctx.capa.pk).update(status=CapaStatus.PLAN_APPROVAL, plan_changed=True)
    refusal = capa_services.approve_refusal(ctx.lead, cur(ctx), 1)
    assert "not after the check that found the plan not effective" in refusal
    with pytest.raises(ValidationError, match="not after the check"):
        approve(ctx)
    assert not PlanApproval.objects.filter(capa=ctx.capa, number=2).exists()


def test_a_plan_sent_without_a_check_is_not_approved(ctx):
    investigate(ctx)
    ctx.action = add(ctx)
    plan(ctx)
    submit(ctx)
    # A plan that was waiting before checks were planned: its check columns are empty.
    Capa.objects.filter(pk=ctx.capa.pk).update(check_plan="", check_from=None)
    refusal = capa_services.approve_refusal(ctx.lead, cur(ctx), 1)
    assert refusal == "Its effectiveness check is not planned: return the plan to plan it."
    before = PlanApproval.objects.count()
    with pytest.raises(ValidationError, match="not planned"):
        approve(ctx)
    assert PlanApproval.objects.count() == before and cur(ctx).status == CapaStatus.PLAN_APPROVAL


def test_approving_signs_the_planned_check(ctx):
    investigate(ctx)
    ctx.action = add(ctx)
    plan(ctx, day=tomorrow())
    submit(ctx)
    approve(ctx)
    approval = PlanApproval.objects.get(capa=ctx.capa)
    signed = signoffs.signed(signoffs.SignOff.objects.get(pk=approval.sign_off_id))["record"]
    assert signed["effectiveness_check"] == {"what": CHECK_WHAT, "from": tomorrow().isoformat()}


# ------------------------------------------------------------------------------ the day


def test_the_check_waits_for_its_day(ctx, monkeypatch):
    to_implementing(ctx)
    plan(ctx, what=LATER, day=tomorrow() + timedelta(days=2), reason=REASON)
    submit(ctx)
    approve(ctx)
    finish(ctx)
    verify(ctx)
    status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    capa = cur(ctx)
    refusal = capa_services.check_refusal(capa, 0, 0, None, TODAY())
    assert refusal == f"The check can be done from {capa.check_from.isoformat()}."
    with pytest.raises(ValidationError, match="The check can be done from"):
        check(ctx)
    assert not CapaCheck.objects.filter(capa=ctx.capa).exists()
    assert not events_of("capa.effectiveness_recorded").exists()
    assert capa_services.check_refusal(capa, 0, 0, None, capa.check_from - timedelta(days=1))
    assert capa_services.check_refusal(capa, 0, 0, None, capa.check_from) == ""
    assert capa_services.check_refusal(capa, 0, 0, None, capa.check_from + timedelta(days=9)) == ""
    on_day(monkeypatch, capa.check_from)
    assert check(ctx).effectiveness == CapaEffectiveness.EFFECTIVE


def test_a_check_planned_today_can_be_done_today(ctx):
    to_effectiveness(ctx)
    assert capa_services.check_refusal(cur(ctx), 0, 0, None, TODAY()) == ""
    assert check(ctx).effectiveness == "effective"


def test_the_page_says_when_the_day_has_not_come(client, ctx):
    to_implementing(ctx)
    plan(ctx, what=LATER, day=tomorrow() + timedelta(days=2), reason=REASON)
    submit(ctx)
    approve(ctx)
    finish(ctx)
    verify(ctx)
    status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    client.force_login(ctx.agent)
    page = client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk])).content.decode()
    assert "(not yet)" in page


# ------------------------------------------------------------------------------ not effective


def test_not_effective_writes_the_row_and_returns_to_implementing(ctx):
    to_effectiveness(ctx)
    before = cur(ctx).approved_revision
    capa = check(ctx, "not_effective", "Errors continued.")
    assert capa.status == CapaStatus.IMPLEMENTING
    assert (capa.effectiveness, capa.effectiveness_note) == ("", "")
    assert capa.effectiveness_checked_by is None and capa.effectiveness_checked_at is None
    row = CapaCheck.objects.get(capa=ctx.capa)
    assert (row.number, row.plan_revision, row.result) == (1, before, "not_effective")
    assert (row.planned, row.planned_from) == (CHECK_WHAT, TODAY())
    assert row.note == "Errors continued." and row.checked_by == ctx.agent
    event = events_of("capa.effectiveness_recorded").get()
    assert event.after["check"] == 1 and event.after["result"] == "not_effective"
    assert event.after["status"] == "implementing"


def test_a_failed_check_is_found_until_a_new_revision_is_approved(ctx):
    fail_first_check(ctx)
    failed = capa_services.failed_check(cur(ctx))
    assert failed.number == 1 and capa_services.check_day(failed) == TODAY()
    assert capa_services.effectiveness_refusal(cur(ctx), 0, 0).startswith("Check 1 found revision")
    with pytest.raises(ValidationError) as caught:
        status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    assert "approved first" in str(caught.value.message_dict["status"])
    assert cur(ctx).status == CapaStatus.IMPLEMENTING
    plan(ctx, what=LATER, day=tomorrow(), reason=REASON)
    submit(ctx)
    assert capa_services.failed_check(cur(ctx)) is not None
    approve(ctx)
    assert capa_services.failed_check(cur(ctx)) is None
    assert status(ctx, CapaStatus.EFFECTIVENESS_CHECK).status == CapaStatus.EFFECTIVENESS_CHECK


def test_a_check_of_the_same_revision_is_not_recorded_after_a_failed_one(ctx):
    fail_first_check(ctx)
    # A CAPA left in Effectiveness check by a check made before checks returned it to Implementing.
    Capa.objects.filter(pk=ctx.capa.pk).update(status=CapaStatus.EFFECTIVENESS_CHECK)
    refusal = capa_services.check_refusal(cur(ctx), 0, 0)
    assert "move it back to Implementing and change the plan" in refusal
    with pytest.raises(ValidationError, match="move it back to Implementing"):
        check(ctx)
    assert CapaCheck.objects.filter(capa=ctx.capa).count() == 1


def test_an_effective_check_writes_the_row_and_the_columns_and_can_close(ctx):
    to_effectiveness(ctx)
    capa = check(ctx, "effective", "No mislabelled tubes.")
    assert capa.status == CapaStatus.EFFECTIVENESS_CHECK
    assert capa.effectiveness == "effective" and capa.effectiveness_note == "No mislabelled tubes."
    assert capa.effectiveness_checked_by == ctx.agent
    row = CapaCheck.objects.get(capa=ctx.capa)
    assert (row.number, row.result, row.note) == (1, "effective", "No mislabelled tubes.")
    assert close(ctx).status == CapaStatus.CLOSED


def test_checks_are_numbered_one_after_another(ctx, monkeypatch):
    second_round(ctx, monkeypatch)
    rows = list(CapaCheck.objects.filter(capa=ctx.capa).order_by("number"))
    assert [(r.number, r.result, r.plan_revision) for r in rows] == [
        (1, "not_effective", 1),
        (2, "effective", 2),
    ]
    # second_round moved the laboratory's date (and the clock) to the planned day.
    assert rows[1].planned == LATER and rows[1].planned_from == TODAY()
    assert timezone.localdate(rows[1].checked_at) == rows[1].planned_from
    assert [r.number for r in capa_selectors.checks_of(cur(ctx))] == [1, 2]


@names("how", ["update", "delete"])
def test_a_check_row_is_never_changed_or_deleted(ctx, how):
    to_effectiveness(ctx)
    check(ctx)
    row = CapaCheck.objects.get(capa=ctx.capa)
    with pytest.raises(DatabaseError), transaction.atomic():
        if how == "update":
            CapaCheck.objects.filter(pk=row.pk).update(note="Rewritten.")
        else:
            CapaCheck.objects.filter(pk=row.pk).delete()
    assert CapaCheck.objects.get(pk=row.pk).note == row.note


def test_a_check_row_of_a_number_already_used_is_refused(ctx):
    to_effectiveness(ctx)
    check(ctx)
    row = CapaCheck.objects.get(capa=ctx.capa)
    with pytest.raises(IntegrityError), transaction.atomic():
        CapaCheck.objects.create(
            capa=row.capa,
            number=1,
            plan_revision=1,
            result="effective",
            note="Again.",
            checked_by=ctx.agent,
            checked_at=timezone.now(),
        )


# ------------------------------------------------------------------------------ closing facts


def test_the_closing_facts_hold_the_planned_check_and_the_earlier_checks(ctx, monkeypatch):
    second_round(ctx, monkeypatch)
    facts = capa_services.closing_facts(cur(ctx))
    # second_round moved the laboratory's date to the planned day.
    assert facts["planned_check"] == {"what": LATER, "from": TODAY().isoformat()}
    [earlier] = facts["earlier_checks"]
    assert earlier["number"] == 1 and earlier["plan_revision"] == 1
    assert earlier["result"] == "Not effective" and earlier["note"] == "Errors continued."
    assert set(earlier) == {"number", "plan_revision", "result", "note", "by", "at"}
    assert facts["effectiveness"]["result"] == "Effective"


def test_without_an_earlier_check_the_list_is_empty(ctx):
    to_checked(ctx)
    facts = capa_services.closing_facts(cur(ctx))
    assert facts["earlier_checks"] == []
    assert facts["planned_check"] == {"what": CHECK_WHAT, "from": TODAY().isoformat()}


def test_a_closing_signed_with_them_is_intact(ctx, monkeypatch):
    second_round(ctx, monkeypatch)
    close(ctx)
    [closing] = capa_selectors.closings(cur(ctx))
    assert closing.intact
    assert closing.signed["planned_check"]["what"] == LATER
    assert len(closing.signed["earlier_checks"]) == 1


def stored_closing(c, number, mutate):
    """A closing stored as `number`, signed over the CAPA's facts after `mutate(facts)`."""
    facts = capa_services.closing_facts(cur(c))
    mutate(facts)
    with transaction.atomic():
        sign_off = signoffs.sign(
            signer=c.lead2,
            meaning=SignOffMeaning.APPROVED,
            record_type="nonconformance.capa",
            record_id=c.capa.pk,
            facts={**facts, "closing": {"number": number, "note": "Checked."}},
        )
        CapaClosing.objects.create(capa=cur(c), number=number, sign_off_id=sign_off.pk)


def drop(*keys):
    def mutate(facts):
        for key in keys:
            del facts[key]

    return mutate


def blank_from(facts):
    facts["planned_check"]["from"] = ""


def blank_what(facts):
    facts["planned_check"]["what"] = ""


def unknown_result(facts):
    facts["earlier_checks"][0]["result"] = "Inconclusive"


CLOSING_CASES = [
    ("both", lambda facts: None, True),
    ("neither", drop("planned_check", "earlier_checks"), True),
    ("only_planned", drop("earlier_checks"), False),
    ("only_earlier", drop("planned_check"), False),
    ("what_without_from", blank_from, False),
    ("from_without_what", blank_what, False),
    ("unknown_result", unknown_result, False),
]


@names("case, mutate, holds", CLOSING_CASES, ids=[case[0] for case in CLOSING_CASES])
def test_a_stored_closing_is_intact_only_when_its_checks_are_complete(
    ctx, monkeypatch, case, mutate, holds
):
    second_round(ctx, monkeypatch)
    stored_closing(ctx, 1, mutate)
    [closing] = capa_selectors.closings(cur(ctx))
    assert closing.intact is holds


def test_a_blank_planned_check_with_no_earlier_checks_is_a_plan_approved_before_checks(ctx):
    to_checked(ctx)

    def old_plan(facts):
        facts["planned_check"] = {"what": "", "from": ""}

    stored_closing(ctx, 1, old_plan)
    [closing] = capa_selectors.closings(cur(ctx))
    assert closing.intact


# ------------------------------------------------------------------------------ the pages


def page_of(client, who, c):
    client.force_login(who)
    response = client.get(reverse("nonconformance:capa-detail", args=[c.capa.pk]))
    assert response.status_code == 200
    return response.content.decode()


def test_the_approve_page_shows_the_planned_check(client, ctx):
    investigate(ctx)
    ctx.action = add(ctx)
    plan(ctx, day=tomorrow())
    submit(ctx)
    client.force_login(ctx.lead)
    page = client.get(reverse("nonconformance:capa-approve", args=[ctx.capa.pk])).content.decode()
    assert "What will be checked" in page and CHECK_WHAT in page
    assert tomorrow().isoformat() in page


def test_the_capa_page_shows_the_planned_check_and_the_approved_one(client, ctx):
    to_implementing(ctx)
    page = page_of(client, ctx.lead, ctx)
    assert "What will be checked" in page and CHECK_WHAT in page
    assert "Can be done from" in page
    assert "Effectiveness check: what will be checked" in page  # the approved revisions panel


def test_the_record_form_shows_the_planned_check(client, ctx):
    to_effectiveness(ctx)
    client.force_login(ctx.agent)
    page = client.get(
        reverse("nonconformance:capa-effectiveness", args=[ctx.capa.pk])
    ).content.decode()
    assert "What will be checked" in page and CHECK_WHAT in page
    assert "Can be done from" in page and TODAY().isoformat() in page


def test_a_plan_approved_before_checks_were_planned_says_so(client, ctx):
    to_implementing(ctx)
    Capa.objects.filter(pk=ctx.capa.pk).update(check_plan="", check_from=None)
    page = page_of(client, ctx.lead, ctx)
    assert "approved before checks were planned" in page


def test_the_capa_page_shows_each_check_and_the_not_effective_notice(client, ctx):
    fail_first_check(ctx)
    page = page_of(client, ctx.lead, ctx)
    assert "Check 1: not effective" in page
    assert "Errors continued." in page
    assert "found revision 1 of the plan not effective" in page
    assert "Revision 1 approved, found not effective: a new revision is needed" in page


def test_the_page_lists_the_checks_newest_first(client, ctx, monkeypatch):
    second_round(ctx, monkeypatch)
    page = page_of(client, ctx.lead, ctx)
    assert page.index("Check 2: effective") < page.index("Check 1: not effective")
    assert "Not effective</" not in page.split("Effectiveness check")[0]


def test_the_history_names_the_planned_check_and_each_recorded_check(client, ctx):
    plan(ctx)
    fail_first_check_via_history(ctx)
    page = page_of(client, ctx.lead, ctx)
    assert "Effectiveness check planned" in page
    assert "Check 1: Not effective" in page


def fail_first_check_via_history(ctx):
    investigate(ctx)
    ctx.action = add(ctx)
    submit(ctx)
    approve(ctx)
    finish(ctx)
    verify(ctx)
    status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    check(ctx, "not_effective", "Errors continued.")


def test_the_closing_page_shows_the_planned_and_earlier_checks(client, ctx, monkeypatch):
    second_round(ctx, monkeypatch)
    client.force_login(ctx.lead2)
    page = client.get(reverse("nonconformance:capa-close", args=[ctx.capa.pk])).content.decode()
    assert "What was to be checked" in page and LATER in page
    assert "Earlier checks (1)" in page and "Errors continued." in page


# ------------------------------------------------------------------------------ migration 0008

BEFORE = [("nonconformance", "0007_capa_evidence")]


def _historical_capa(state, user, **extra):
    historical = state.apps.get_model("nonconformance", "Capa")
    return historical.objects.create(
        title="Old CAPA",
        problem="Raised before checks were planned.",
        origin="trend",
        status="effectiveness_check",
        raised_by_id=user.pk,
        owner_id=user.pk,
        approved_revision=2,
        effectiveness="effective",
        effectiveness_note="Checked a month of samples.",
        effectiveness_checked_by_id=user.pk,
        effectiveness_checked_at=timezone.now(),
        **extra,
    )


def _at_0007():
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    return leaves, MigrationExecutor(connection).migrate(BEFORE)


@pytest.mark.django_db(transaction=True)
def test_the_migration_copies_the_current_check_as_check_one(make_user):
    user = make_user("migrating", "supervisor")
    leaves, state = _at_0007()
    try:
        old = _historical_capa(state, user)
        unchecked = state.apps.get_model("nonconformance", "Capa").objects.create(
            title="Not checked yet", problem="Still open.", origin="trend", raised_by_id=user.pk
        )
        assert "check_plan" not in {f.name for f in old._meta.get_fields()}
    finally:
        MigrationExecutor(connection).migrate(leaves)
    [copied] = CapaCheck.objects.all()
    assert copied.capa_id == old.pk and copied.number == 1 and copied.plan_revision == 2
    assert (copied.planned, copied.planned_from) == ("", None)
    assert copied.result == "effective" and copied.note == "Checked a month of samples."
    assert copied.checked_by_id == user.pk
    assert copied.checked_at == Capa.objects.get(pk=old.pk).effectiveness_checked_at
    assert not CapaCheck.objects.filter(capa_id=unchecked.pk).exists()
    capa = Capa.objects.get(pk=old.pk)
    assert capa.check_plan == "" and capa.check_from is None


@pytest.mark.django_db(transaction=True)
def test_the_migration_is_reversed_right_after_it_and_applied_again(make_user):
    user = make_user("migrating", "supervisor")
    leaves, state = _at_0007()
    try:
        _historical_capa(state, user)
    finally:
        MigrationExecutor(connection).migrate(leaves)
    assert CapaCheck.objects.count() == 1
    try:
        MigrationExecutor(connection).migrate(BEFORE)
        assert "nonconformance_capacheck" not in connection.introspection.table_names()
    finally:
        MigrationExecutor(connection).migrate(leaves)
    assert CapaCheck.objects.count() == 1


@names("blocker", ["planned", "extra_check"])
@pytest.mark.django_db(transaction=True)
def test_the_migration_is_not_reversed_with_a_planned_check_or_another_check(make_user, blocker):
    user = make_user("migrating", "supervisor")
    leaves, state = _at_0007()
    try:
        old = _historical_capa(state, user)
    finally:
        MigrationExecutor(connection).migrate(leaves)
    try:
        if blocker == "planned":
            Capa.objects.filter(pk=old.pk).update(check_plan=CHECK_WHAT, check_from=TODAY())
        else:
            CapaCheck.objects.create(
                capa_id=old.pk,
                number=2,
                plan_revision=3,
                result="not_effective",
                note="A second check.",
                checked_by_id=user.pk,
                checked_at=timezone.now(),
            )
        with pytest.raises(DatabaseError, match="0008 cannot be reversed"):
            MigrationExecutor(connection).migrate(BEFORE)
    finally:
        MigrationExecutor(connection).migrate(leaves)
    assert "nonconformance_capacheck" in connection.introspection.table_names()
    assert CapaCheck.objects.filter(capa_id=old.pk).count() == (
        2 if blocker == "extra_check" else 1
    )


# ------------------------------------------------------------------------------ the seed


def test_the_seeded_demo_plans_the_checks_of_both_capas(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    courier = Capa.objects.get(title="Courier pickup changes reach the laboratory")
    seal = Capa.objects.get(title="Refrigerator door seals wear out before the yearly service")
    assert courier.check_plan and courier.check_from and courier.approved_revision == 1
    approval = PlanApproval.objects.get(capa=courier, number=1)
    signed = signoffs.signed(signoffs.SignOff.objects.get(pk=approval.sign_off_id))["record"]
    assert signed["effectiveness_check"] == {
        "what": courier.check_plan,
        "from": courier.check_from.isoformat(),
    }
    assert seal.check_plan and seal.check_from and seal.approved_revision == 0
    assert not PlanApproval.objects.filter(capa=seal).exists()
