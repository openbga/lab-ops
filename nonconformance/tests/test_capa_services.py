"""Tests for nonconformance.capa_services: who works a CAPA, stale and closed refusals, the plan
and its signed approvals, actions, status moves, closing and reopening, links to nonconformances
and the CAPA decision, the database triggers, and the laboratory's lists. All data is synthetic."""

import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from django.http import Http404
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent, LabModule, SignOff
from core.modules import ModuleOff
from nonconformance import capa_services, services
from nonconformance.models import (
    Capa,
    CapaAction,
    CapaLink,
    CapaSettings,
    CapaStatus,
    NonconformanceCapaDecision,
    PlanApproval,
    Status,
)
from nonconformance.tests.conftest import plan_check_for  # noqa: E402

pytestmark = pytest.mark.django_db

names = pytest.mark.parametrize
TODAY = timezone.localdate
STALE = re.escape(capa_services.STALE)
CLOSED = re.escape(capa_services.CLOSED)


def fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


def row(obj):
    return type(obj).objects.filter(pk=obj.pk).values().get()


def audit_count():
    return AuditEvent.objects.count()


def events(action):
    return AuditEvent.objects.filter(action=action).count()


# ------------------------------------------------------------------------------ fixtures


@pytest.fixture
def helper(make_user):
    """A technical staff member who owns nothing and is assigned nothing."""
    return make_user("helper", "technical")


@pytest.fixture
def ctx(module_on, lead, lead2, agent, tech, helper, admin, no_role, portal, make_user):
    """An open CAPA owned by `agent` (client services), raised by a separate supervisor."""
    capa = capa_services.raise_capa(
        actor=make_user("capa-intake", "supervisor"),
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
        no_role=no_role,
        portal=portal,
        action=None,
        nc=None,
        link=None,
    )


def cur(c):
    return fresh(c.capa)


def rev(c):
    return cur(c).revision


MISSING = object()


def _r(c, revision):
    """The revision to send: the current one by default, none at all for MISSING."""
    if revision is MISSING:
        return None
    return rev(c) if revision is None else revision


def investigate(c, **extra):
    values = {
        "extent": "",
        "risk_level": "",
        "risk_reasoning": "",
        "root_cause": "Labels were printed from a stale list.",
        "root_cause_method": "",
    }
    values.update(extra)
    return capa_services.record_investigation(
        reason="Record the findings of the review.",
        actor=c.agent,
        capa=cur(c),
        expected_revision=rev(c),
        **values,
    )


def add(c, *, actor=None, **extra):
    values = {
        "kind": "corrective",
        "description": "Retrain the receiving bench.",
        "owner": c.tech,
        "due_on": TODAY() + timedelta(days=7),
        "done_when": "The training log is signed.",
    }
    values.update(extra)
    return capa_services.add_action(
        reason="Address the cause found in the review.",
        actor=actor or c.agent,
        capa=cur(c),
        expected_revision=rev(c),
        **values,
    )


def plan_check(c):
    """Plan the check the plan needs before it is sent (once; later revisions keep theirs)."""
    return plan_check_for(c.agent, c.capa)


def submit(c, actor=None):
    plan_check(c)
    return capa_services.submit_plan(
        note="The proposed plan is ready for review.",
        actor=actor or c.agent,
        capa=cur(c),
        expected_revision=rev(c),
    )


def approve(c, actor=None, **extra):
    return capa_services.approve_plan(
        reason="The proposed actions address the cause.",
        actor=actor or c.lead,
        capa=cur(c),
        expected_revision=rev(c),
        **extra,
    )


def finish(c, action=None, actor=None, note="Done and checked."):
    return capa_services.finish_action(
        actor=actor or c.tech,
        capa=cur(c),
        expected_revision=rev(c),
        action=action or c.action,
        note=note,
    )


def verify(c, action=None, actor=None, result="verified", note="Checked the completion evidence."):
    """Verify a done action: by default the CAPA's owner, who is neither its person nor whoever
    finished it (a supervisor when the owner is the person, as in tests that give `agent` both)."""
    if actor is None:
        actor = c.lead if c.agent == c.tech else c.agent
    return capa_services.verify_action(
        actor=actor,
        capa=cur(c),
        expected_revision=rev(c),
        action=action or c.action,
        result=result,
        note=note,
    )


def status(c, target, actor=None):
    return capa_services.change_status(
        reason="Move to the next stage of the investigation.",
        actor=actor or c.agent,
        capa=cur(c),
        expected_revision=rev(c),
        status=target,
    )


def check(c, result="effective", note="Checked a month of samples.", actor=None):
    return capa_services.record_effectiveness(
        actor=actor or c.agent, capa=cur(c), expected_revision=rev(c), result=result, note=note
    )


def close(c, actor=None, note="Closed after the check."):
    return capa_services.close(
        actor=actor or c.lead2, capa=cur(c), expected_revision=rev(c), note=note
    )


def reopen(c, actor=None, reason="It happened again."):
    return capa_services.reopen(
        actor=actor or c.lead, capa=cur(c), expected_revision=rev(c), reason=reason
    )


def to_plan_approval(c):
    investigate(c)
    c.action = add(c)
    return submit(c)


def to_implementing(c):
    to_plan_approval(c)
    return approve(c)


def to_effectiveness(c):
    to_implementing(c)
    finish(c)
    verify(c)
    return status(c, CapaStatus.EFFECTIVENESS_CHECK)


def to_checked(c):
    to_effectiveness(c)
    return check(c)


def to_closed(c):
    to_checked(c)
    return close(c)


def make_nc(c, owner="agent"):
    return services.raise_nonconformance(
        actor=c.lead,
        title="Sample labelling error",
        description="A tube was labelled with the wrong identifier.",
        source="internal",
        severity="minor",
        owner=getattr(c, owner) if owner else None,
    )


def link_nc(c, nc=None):
    c.nc = nc or make_nc(c)
    c.link = capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=c.lead,
        capa=cur(c),
        expected_revision=rev(c),
        nc=c.nc,
    )
    return c.link


def ready_nc(c, owner="agent", close_it=False):
    """An open nonconformance in Verification that only lacks its CAPA decision."""
    nc = make_nc(c, owner)
    owner_user = getattr(c, owner) if owner else c.lead
    nc = services.change_status(
        reason="Move to the next stage of the investigation.",
        actor=owner_user,
        nc=nc,
        expected_revision=nc.revision,
        status=Status.VERIFICATION,
    )
    nc = services.record_impact(
        reason="Document the results review.",
        actor=owner_user,
        nc=nc,
        expected_revision=nc.revision,
        impact="none",
        impact_assessment="Reviewed the affected orders; none.",
    )
    return services.record_effectiveness(
        actor=owner_user,
        nc=nc,
        expected_revision=nc.revision,
        result="no_action_needed",
        note="Check complete.",
    )


def no_capa(c, nc, actor=None, note="No CAPA needed: a one-off slip."):
    return capa_services.record_no_capa(
        actor=actor or c.lead, nc=nc, expected_revision=fresh(nc).revision, note=note
    )


def close_nc(c, nc):
    nc = fresh(nc)
    return services.close(actor=c.lead2, nc=nc, expected_revision=nc.revision, note="Checked.")


def decision(nc):
    found = NonconformanceCapaDecision.objects.filter(nonconformance_id=nc.pk).first()
    return found.decision if found else ""


# ------------------------------------------------------------------------------ the calls
# One valid change per service: (prepare the state, make the change, audit action, usual actor).


def _none(c):
    return None


def _prep_action(c):
    c.action = add(c)


def _prep_submit(c):
    investigate(c)
    c.action = add(c)
    plan_check(c)


def _prep_link(c):
    c.nc = make_nc(c)


def _prep_unlink(c):
    link_nc(c)


def _prep_finish(c):
    to_implementing(c)


def _prep_checked(c):
    to_checked(c)


def _prep_closed(c):
    to_closed(c)


def _w_details(c, actor, revision=None):
    return capa_services.update_details(
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
        title="A new title",
        problem="A new problem statement.",
        origin="complaint",
        reason="Synthetic correction",
    )


def _w_set_owner(c, actor, revision=None):
    return capa_services.set_owner(
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
        owner=c.lead2,
        reason="Handover.",
    )


def _w_investigation(c, actor, revision=None):
    return capa_services.record_investigation(
        reason="Record the findings of the review.",
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
        extent="Two other benches were checked.",
        risk_level="",
        risk_reasoning="Low chance of a wrong result.",
        root_cause="Labels were printed from a stale list.",
        root_cause_method="",
    )


def _w_status(c, actor, revision=None):
    return capa_services.change_status(
        reason="Move to the next stage of the investigation.",
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
        status=CapaStatus.INVESTIGATING,
    )


def _w_add_action(c, actor, revision=None):
    return capa_services.add_action(
        reason="Address the cause found in the review.",
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
        kind="preventive",
        description="Check the label printer weekly.",
        owner=c.tech,
        due_on=TODAY() + timedelta(days=14),
        done_when="The weekly check is on the bench list.",
    )


def _w_update_action(c, actor, revision=None):
    return capa_services.update_action(
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
        action=c.action,
        kind="corrective",
        description="Retrain the whole receiving team.",
        owner=c.tech,
        due_on=c.action.due_on,
        done_when=c.action.done_when,
        reason="Wider scope.",
    )


def _w_remove_action(c, actor, revision=None):
    return capa_services.remove_action(
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
        action=c.action,
        reason="No longer needed.",
    )


def _w_finish(c, actor, revision=None):
    return capa_services.finish_action(
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
        action=c.action,
        note="Training held.",
    )


def _w_submit(c, actor, revision=None):
    return capa_services.submit_plan(
        note="The proposed plan is ready for review.",
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
    )


def _w_return(c, actor, revision=None):
    return capa_services.return_plan(
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
        reason="The due dates are too tight.",
    )


def _w_link(c, actor, revision=None):
    return capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
        nc=c.nc,
    )


def _w_unlink(c, actor, revision=None):
    return capa_services.unlink_nonconformance(
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
        link=c.link,
        reason="Linked by mistake.",
    )


def _w_effectiveness(c, actor, revision=None):
    return capa_services.record_effectiveness(
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
        result="not_effective",
        note="Errors continued.",
    )


def _w_approve(c, actor, revision=None):
    return capa_services.approve_plan(
        reason="The proposed actions address the cause.",
        actor=actor,
        capa=c.capa,
        expected_revision=_r(c, revision),
    )


def _w_close(c, actor, revision=None):
    return capa_services.close(
        actor=actor, capa=c.capa, expected_revision=_r(c, revision), note="Closing."
    )


def _w_reopen(c, actor, revision=None):
    return capa_services.reopen(
        actor=actor, capa=c.capa, expected_revision=_r(c, revision), reason="Happened again."
    )


# Changes the owner or a supervisor makes to an open CAPA.
WORK = {
    "update_details": (_none, _w_details, "capa.updated"),
    "record_investigation": (_none, _w_investigation, "capa.investigation_recorded"),
    "change_status": (_none, _w_status, "capa.status_changed"),
    "add_action": (_none, _w_add_action, "capa_action.added"),
    "update_action": (_prep_action, _w_update_action, "capa_action.updated"),
    "remove_action": (_prep_action, _w_remove_action, "capa_action.removed"),
    "submit_plan": (_prep_submit, _w_submit, "capa.plan_submitted"),
    "return_plan": (to_plan_approval, _w_return, "capa.plan_returned"),
    "link_nonconformance": (_prep_link, _w_link, "capa.nonconformance_linked"),
    "unlink_nonconformance": (_prep_unlink, _w_unlink, "capa.nonconformance_unlinked"),
    "record_effectiveness": (to_effectiveness, _w_effectiveness, "capa.effectiveness_recorded"),
}
# Every change on a CAPA, with the account that usually makes it.
EVERY = {
    **{name: (*entry, "agent") for name, entry in WORK.items()},
    "set_owner": (_none, _w_set_owner, "capa.owner_changed", "lead"),
    "finish_action": (_prep_finish, _w_finish, "capa_action.done", "tech"),
    "approve_plan": (to_plan_approval, _w_approve, "capa.plan_approved", "lead"),
    "close": (_prep_checked, _w_close, "capa.closed", "lead2"),
    "reopen": (_prep_closed, _w_reopen, "capa.reopened", "lead"),
}
WORKED_WHEN_CLOSED = sorted([*WORK, "set_owner", "finish_action"])


# ------------------------------------------------------------------------------ opening a CAPA


@names("actor_name", ["lead", "admin"])
def test_a_supervisor_raises_a_capa(ctx, actor_name):
    actor = getattr(ctx, actor_name)
    capa = capa_services.raise_capa(
        actor=actor,
        title="Trend in late results",
        problem="Results were late on four days.",
        origin="trend",
    )
    assert capa.number == f"CAPA-{capa.pk:06d}"
    assert capa.status == CapaStatus.OPEN and capa.revision == 1
    assert capa.owner is None and capa.raised_by == actor
    event = AuditEvent.objects.filter(action="capa.raised", object_id=str(capa.pk)).get()
    assert event.actor == actor


@names("actor_name", ["agent", "tech", "helper", "no_role", "portal"])
def test_only_a_supervisor_raises_a_capa(ctx, actor_name):
    before = (audit_count(), Capa.objects.count())
    with pytest.raises(PermissionDenied):
        capa_services.raise_capa(
            actor=getattr(ctx, actor_name), title="T", problem="P", origin="trend"
        )
    assert (audit_count(), Capa.objects.count()) == before


def test_a_supervisor_chooses_the_owner_when_raising(ctx):
    capa = capa_services.raise_capa(
        actor=ctx.lead, title="T", problem="P", origin="preventive", owner=ctx.tech
    )
    assert capa.owner == ctx.tech


@names("actor_name", ["agent", "tech"])
def test_a_non_supervisor_cannot_choose_the_owner_by_raising(ctx, actor_name):
    with pytest.raises(PermissionDenied):
        capa_services.raise_capa(
            actor=getattr(ctx, actor_name),
            title="T",
            problem="P",
            origin="trend",
            owner=ctx.agent,
        )


@names("owner_name", ["portal", "no_role"])
def test_the_owner_must_be_staff(ctx, owner_name):
    with pytest.raises(ValidationError) as caught:
        capa_services.raise_capa(
            actor=ctx.lead,
            title="T",
            problem="P",
            origin="trend",
            owner=getattr(ctx, owner_name),
        )
    assert "owner" in caught.value.message_dict


@names(
    "values, field",
    [
        ({"title": " "}, "title"),
        ({"problem": ""}, "problem"),
        ({"origin": "gossip"}, "origin"),
        ({"title": "x" * 161}, "title"),
    ],
)
def test_raising_checks_the_details(ctx, values, field):
    details = {"title": "T", "problem": "P", "origin": "trend", **values}
    with pytest.raises(ValidationError) as caught:
        capa_services.raise_capa(actor=ctx.lead, **details)
    assert field in caught.value.message_dict


def test_raising_is_refused_while_the_module_is_off(ctx):
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    with pytest.raises(ModuleOff):
        capa_services.raise_capa(actor=ctx.lead, title="T", problem="P", origin="trend")


# ------------------------------------------------------------------------------ opening from a NC


@names("actor_name", ["agent", "lead", "admin"])
def test_the_owner_or_a_supervisor_opens_a_capa_from_a_nonconformance(ctx, actor_name):
    nc = make_nc(ctx)
    actor = getattr(ctx, actor_name)
    capa = capa_services.open_from_nonconformance(
        reason="Follow-up is needed to prevent recurrence.",
        actor=actor,
        nc=nc,
        expected_revision=nc.revision,
        title="Labelling",
        problem="Wrong identifier on a tube.",
    )
    assert capa.origin == "nonconformance" and capa.raised_by == actor
    link = CapaLink.objects.get(capa=capa, nonconformance=nc)
    assert link.removed_at is None
    assert decision(nc) == "needed"
    assert fresh(nc).revision == nc.revision + 1


@names("actor_name", ["tech", "helper"])
def test_others_cannot_open_a_capa_from_a_nonconformance(ctx, actor_name):
    nc = make_nc(ctx)
    before = (audit_count(), Capa.objects.count(), row(nc))
    with pytest.raises(PermissionDenied):
        capa_services.open_from_nonconformance(
            reason="Follow-up is needed to prevent recurrence.",
            actor=getattr(ctx, actor_name),
            nc=nc,
            expected_revision=nc.revision,
            title="T",
            problem="P",
        )
    assert (audit_count(), Capa.objects.count(), row(nc)) == before


def test_a_closed_nonconformance_cannot_open_a_capa(ctx):
    nc = ready_nc(ctx)
    no_capa(ctx, nc)
    nc = close_nc(ctx, nc)
    with pytest.raises(ValidationError):
        capa_services.open_from_nonconformance(
            reason="Follow-up is needed to prevent recurrence.",
            actor=ctx.lead,
            nc=nc,
            expected_revision=nc.revision,
            title="T",
            problem="P",
        )


def test_opening_from_a_nonconformance_refuses_a_stale_revision(ctx):
    nc = make_nc(ctx)
    with pytest.raises(ValidationError):
        capa_services.open_from_nonconformance(
            reason="Follow-up is needed to prevent recurrence.",
            actor=ctx.lead,
            nc=nc,
            expected_revision=nc.revision - 1,
            title="T",
            problem="P",
        )


def test_the_owner_of_a_nonconformance_does_not_choose_the_capa_owner(ctx):
    nc = make_nc(ctx)
    with pytest.raises(PermissionDenied):
        capa_services.open_from_nonconformance(
            reason="Follow-up is needed to prevent recurrence.",
            actor=ctx.agent,
            nc=nc,
            expected_revision=nc.revision,
            title="T",
            problem="P",
            owner=ctx.tech,
        )


def test_a_supervisor_chooses_the_capa_owner_when_opening_from_a_nonconformance(ctx):
    nc = make_nc(ctx)
    capa = capa_services.open_from_nonconformance(
        reason="Follow-up is needed to prevent recurrence.",
        actor=ctx.lead,
        nc=nc,
        expected_revision=nc.revision,
        title="T",
        problem="P",
        owner=ctx.tech,
    )
    assert capa.owner == ctx.tech


def test_opening_from_a_nonconformance_replaces_a_no_capa_decision(ctx):
    nc = ready_nc(ctx)
    no_capa(ctx, nc)
    with pytest.raises(ValidationError):
        capa_services.record_no_capa(
            actor=ctx.lead,
            nc=fresh(nc),
            expected_revision=fresh(nc).revision,
            note="No CAPA needed: a one-off slip.",
        )
    nc = fresh(nc)
    capa_services.open_from_nonconformance(
        reason="Follow-up is needed to prevent recurrence.",
        actor=ctx.lead,
        nc=nc,
        expected_revision=nc.revision,
        title="T",
        problem="P",
    )
    assert decision(nc) == "needed"


# ------------------------------------------------------------------------------ who works


@names(
    "user_name, owned, expected",
    [("agent", True, True), ("lead", True, True), ("tech", True, False), ("agent", False, False)],
)
def test_can_work(ctx, user_name, owned, expected):
    capa = cur(ctx)
    if not owned:
        capa.owner = None
    assert capa_services.can_work(getattr(ctx, user_name), capa) is expected


@names("name", sorted(WORK))
@names("actor_name", ["agent", "lead", "admin"])
def test_the_owner_or_a_supervisor_works_a_capa(ctx, name, actor_name):
    prepare, call, action_name = WORK[name]
    prepare(ctx)
    before_revision, before_events = rev(ctx), events(action_name)
    call(ctx, getattr(ctx, actor_name))
    assert rev(ctx) == before_revision + 1
    assert events(action_name) == before_events + 1


@names("name", sorted(EVERY))
def test_every_change_advances_the_revision_by_one_and_writes_its_event(ctx, name):
    prepare, call, action_name, actor_name = EVERY[name]
    prepare(ctx)
    before_revision, before_events = rev(ctx), events(action_name)
    call(ctx, getattr(ctx, actor_name))
    assert rev(ctx) == before_revision + 1
    assert events(action_name) == before_events + 1
    event = AuditEvent.objects.filter(action=action_name).latest("occurred_at")
    assert event.actor == getattr(ctx, actor_name)


def test_a_details_change_records_its_reason_and_values_before_and_after(ctx):
    _w_details(ctx, ctx.agent)
    event = AuditEvent.objects.get(action="capa.updated")
    assert event.reason == "Synthetic correction"
    assert event.before["title"] == "Repeated label errors"
    assert event.after["title"] == "A new title"
    assert cur(ctx).title == "A new title" and cur(ctx).origin == "complaint"


@names("name", sorted(WORK))
@names("actor_name", ["tech", "helper"])
def test_other_staff_cannot_work_a_capa(ctx, name, actor_name):
    prepare, call, _ = WORK[name]
    prepare(ctx)
    before = (audit_count(), row(ctx.capa))
    with pytest.raises(PermissionDenied):
        call(ctx, getattr(ctx, actor_name))
    assert (audit_count(), row(ctx.capa)) == before


@names("name", sorted(EVERY))
@names("actor_name", ["no_role", "portal"])
def test_accounts_without_a_staff_role_cannot_change_a_capa(ctx, name, actor_name):
    prepare, call, _, _ = EVERY[name]
    prepare(ctx)
    before = (audit_count(), row(ctx.capa))
    with pytest.raises(PermissionDenied):
        call(ctx, getattr(ctx, actor_name))
    assert (audit_count(), row(ctx.capa)) == before


@names("name", sorted(EVERY))
def test_a_stale_revision_is_refused(ctx, name):
    prepare, call, _, actor_name = EVERY[name]
    prepare(ctx)
    before = (audit_count(), row(ctx.capa))
    with pytest.raises(ValidationError, match=STALE):
        call(ctx, getattr(ctx, actor_name), rev(ctx) - 1)
    assert (audit_count(), row(ctx.capa)) == before


@names("name", sorted(EVERY))
def test_a_missing_revision_is_refused(ctx, name):
    prepare, call, _, actor_name = EVERY[name]
    prepare(ctx)
    with pytest.raises(ValidationError, match=STALE):
        call(ctx, getattr(ctx, actor_name), MISSING)


@names("name", WORKED_WHEN_CLOSED)
def test_a_closed_capa_does_not_change(ctx, name):
    ctx.nc = make_nc(ctx)
    to_closed(ctx)
    ctx.link = None
    before = (audit_count(), row(ctx.capa))
    with pytest.raises(ValidationError, match=CLOSED):
        EVERY[name][1](ctx, ctx.lead)
    assert (audit_count(), row(ctx.capa)) == before


@names("name", sorted(EVERY))
def test_every_change_is_refused_while_the_module_is_off(ctx, name):
    prepare, call, _, actor_name = EVERY[name]
    prepare(ctx)
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    before = (audit_count(), row(ctx.capa))
    with pytest.raises(ModuleOff):
        call(ctx, getattr(ctx, actor_name))
    assert (audit_count(), row(ctx.capa)) == before


def test_the_module_switch_applies_to_opening_from_a_nonconformance(ctx):
    nc = make_nc(ctx)
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    with pytest.raises(ModuleOff):
        capa_services.open_from_nonconformance(
            reason="Follow-up is needed to prevent recurrence.",
            actor=ctx.lead,
            nc=nc,
            expected_revision=nc.revision,
            title="T",
            problem="P",
        )


def test_an_unknown_capa_is_not_found(ctx):
    with pytest.raises(Http404):
        capa_services.update_details(
            actor=ctx.lead,
            capa=999999,
            expected_revision=1,
            title="T",
            problem="P",
            origin="trend",
            reason="R",
        )


# ------------------------------------------------------------------------------ details and owner


def test_details_need_a_change_and_a_reason(ctx):
    capa = cur(ctx)
    same = {"title": capa.title, "problem": capa.problem, "origin": capa.origin}
    with pytest.raises(ValidationError):
        capa_services.update_details(
            actor=ctx.lead, capa=capa, expected_revision=capa.revision, reason="R", **same
        )
    with pytest.raises(ValidationError) as caught:
        capa_services.update_details(
            actor=ctx.lead,
            capa=capa,
            expected_revision=capa.revision,
            reason=" ",
            **{**same, "title": "New"},
        )
    assert "reason" in caught.value.message_dict


def test_only_a_supervisor_sets_the_owner(ctx):
    for actor in (ctx.agent, ctx.tech):
        with pytest.raises(PermissionDenied):
            _w_set_owner(ctx, actor)
    assert cur(ctx).owner == ctx.agent
    capa = _w_set_owner(ctx, ctx.lead)
    assert capa.owner == ctx.lead2
    event = AuditEvent.objects.get(action="capa.owner_changed")
    assert event.before == {"owner": ctx.agent.pk} and event.after == {"owner": ctx.lead2.pk}


def test_the_owner_is_changed_to_someone_else_and_to_staff(ctx):
    with pytest.raises(ValidationError):
        capa_services.set_owner(
            reason="Assign someone to investigate.",
            actor=ctx.lead,
            capa=cur(ctx),
            expected_revision=rev(ctx),
            owner=ctx.agent,
        )
    with pytest.raises(ValidationError):
        capa_services.set_owner(
            reason="Assign someone to investigate.",
            actor=ctx.lead,
            capa=cur(ctx),
            expected_revision=rev(ctx),
            owner=ctx.portal,
        )


def test_the_previous_owner_no_longer_works_the_capa(ctx):
    _w_set_owner(ctx, ctx.lead)
    with pytest.raises(PermissionDenied):
        _w_details(ctx, ctx.agent)


# ------------------------------------------------------------------------------ the plan


def test_actions_start_planned(ctx):
    action = add(ctx)
    assert action.state == "planned" and action.approved_in is None
    assert action.owner == ctx.tech and action.created_by == ctx.agent
    assert action.capa_id == ctx.capa.pk


@names(
    "values, field",
    [
        ({"kind": "wish"}, "kind"),
        ({"description": " "}, "description"),
        ({"done_when": ""}, "done_when"),
        ({"due_on": None}, "due_on"),
        ({"due_on": TODAY() - timedelta(days=1)}, "due_on"),
        ({"owner": None}, "owner"),
    ],
)
def test_an_action_is_checked(ctx, values, field):
    with pytest.raises(ValidationError) as caught:
        add(ctx, **values)
    assert field in caught.value.message_dict
    assert CapaAction.objects.count() == 0


def test_an_action_person_must_be_staff(ctx):
    with pytest.raises(ValidationError) as caught:
        add(ctx, owner=ctx.portal)
    assert "owner" in caught.value.message_dict


def test_the_plan_is_not_sent_without_a_root_cause(ctx):
    add(ctx)
    with pytest.raises(ValidationError, match="root cause"):
        submit(ctx)
    assert cur(ctx).status == CapaStatus.OPEN


def test_the_plan_is_not_sent_without_actions(ctx):
    investigate(ctx)
    with pytest.raises(ValidationError, match="at least one action"):
        submit(ctx)


def test_removed_actions_do_not_count_for_sending(ctx):
    investigate(ctx)
    action = add(ctx)
    capa_services.remove_action(
        actor=ctx.agent, capa=cur(ctx), expected_revision=rev(ctx), action=action, reason="No."
    )
    with pytest.raises(ValidationError, match="at least one action"):
        submit(ctx)


def test_sending_the_plan_waits_for_approval(ctx):
    capa = to_plan_approval(ctx)
    assert capa.status == CapaStatus.PLAN_APPROVAL
    with pytest.raises(ValidationError, match="already waiting"):
        submit(ctx)


def test_an_unchanged_approved_plan_is_not_sent_again(ctx):
    to_implementing(ctx)
    with pytest.raises(ValidationError, match="has not changed since revision 1"):
        submit(ctx)


def test_a_changed_approved_plan_is_sent_again(ctx):
    to_implementing(ctx)
    add(ctx, description="Add a second check.")
    assert submit(ctx).status == CapaStatus.PLAN_APPROVAL


@names("call", ["add", "update", "remove"])
def test_the_plan_does_not_change_while_it_waits_for_approval(ctx, call):
    to_plan_approval(ctx)
    before = (audit_count(), row(ctx.capa))
    with pytest.raises(ValidationError, match=re.escape(capa_services.PLAN_WAITING)):
        {"add": _w_add_action, "update": _w_update_action, "remove": _w_remove_action}[call](
            ctx, ctx.agent
        )
    assert (audit_count(), row(ctx.capa)) == before


@names("call", ["add", "update", "remove"])
def test_the_plan_does_not_change_in_the_effectiveness_check(ctx, call):
    to_effectiveness(ctx)
    ctx.action = fresh(ctx.action)
    with pytest.raises(ValidationError, match=re.escape(capa_services.PLAN_FROZEN)):
        {"add": _w_add_action, "update": _w_update_action, "remove": _w_remove_action}[call](
            ctx, ctx.agent
        )


def test_returning_a_plan_needs_a_reason(ctx):
    to_plan_approval(ctx)
    with pytest.raises(ValidationError) as caught:
        capa_services.return_plan(
            actor=ctx.lead, capa=cur(ctx), expected_revision=rev(ctx), reason=" "
        )
    assert "reason" in caught.value.message_dict
    assert cur(ctx).status == CapaStatus.PLAN_APPROVAL


def test_a_plan_never_approved_returns_to_investigating(ctx):
    to_plan_approval(ctx)
    assert _w_return(ctx, ctx.lead).status == CapaStatus.INVESTIGATING


def test_a_plan_approved_before_returns_to_implementing(ctx):
    to_implementing(ctx)
    add(ctx, description="A second check.")
    submit(ctx)
    assert _w_return(ctx, ctx.lead).status == CapaStatus.IMPLEMENTING


def test_only_a_plan_waiting_for_approval_is_returned(ctx):
    with pytest.raises(ValidationError, match="not waiting"):
        _w_return(ctx, ctx.lead)


# ------------------------------------------------------------------------------ approving


@names("actor_name", ["agent", "tech", "helper"])
def test_only_a_supervisor_approves_a_plan(ctx, actor_name):
    to_plan_approval(ctx)
    with pytest.raises(PermissionDenied):
        approve(ctx, actor=getattr(ctx, actor_name))
    assert PlanApproval.objects.count() == 0
    assert cur(ctx).status == CapaStatus.PLAN_APPROVAL


def test_a_supervisor_who_owns_the_capa_approves(ctx):
    to_plan_approval(ctx)
    _w_set_owner(ctx, ctx.lead)
    # lead2 now owns it; an owner who is a supervisor may approve
    assert approve(ctx, actor=ctx.lead2).approved_revision == 1


def test_only_a_plan_sent_for_approval_is_approved(ctx):
    with pytest.raises(ValidationError, match="sent for approval"):
        approve(ctx)


def test_a_changed_password_hash_refuses_the_signature(ctx):
    to_plan_approval(ctx)
    before = (audit_count(), SignOff.objects.count(), row(ctx.capa))
    with pytest.raises(ValidationError) as caught:
        approve(ctx, password_hash="not-the-stored-hash")
    assert "confirm_password" in caught.value.message_dict
    assert (audit_count(), SignOff.objects.count(), row(ctx.capa)) == before
    assert PlanApproval.objects.count() == 0


def test_the_stored_password_hash_is_accepted(ctx):
    to_plan_approval(ctx)
    capa = approve(ctx, password_hash=fresh(ctx.lead).password, request_ref="req-1")
    assert capa.approved_revision == 1
    assert SignOff.objects.get().request_ref == "req-1"


def test_an_admin_approves_as_a_supervisor(ctx):
    to_plan_approval(ctx)
    approve(ctx, actor=ctx.admin)
    assert SignOff.objects.get().signed_by_id == ctx.admin.pk


def test_approving_signs_the_plan_and_opens_it(ctx):
    to_plan_approval(ctx)
    action = fresh(ctx.action)
    assert action.state == "planned"
    capa = approve(ctx)
    approval = PlanApproval.objects.get(capa=capa)
    assert approval.number == 1
    sign_off = SignOff.objects.get(pk=approval.sign_off_id)
    assert signoffs.intact(sign_off)
    assert sign_off.meaning == "approved"
    assert sign_off.record_type == "nonconformance.capa" and sign_off.record_id == capa.pk
    assert sign_off.signed_by_id == ctx.lead.pk
    assert [s.pk for s in signoffs.for_record("nonconformance.capa", capa.pk)] == [sign_off.pk]
    facts = signoffs.signed(sign_off)["record"]
    assert facts["plan_revision"] == 1
    assert [a["id"] for a in facts["actions"]] == [action.pk]
    assert facts["actions"][0]["description"] == action.description
    assert facts["removed_since_last_approval"] == []
    assert facts["capa"]["root_cause"] == "Labels were printed from a stale list."
    assert facts["capa"]["id"] == capa.pk and facts["capa"]["number"] == capa.number
    action = fresh(action)
    assert action.state == "open" and action.approved_in == 1
    assert capa.status == CapaStatus.IMPLEMENTING
    assert capa.plan_changed is False and capa.approved_revision == 1
    event = AuditEvent.objects.get(action="capa.plan_approved")
    assert event.after["sign_off"] == sign_off.pk and event.after["actions_opened"] == [action.pk]


def test_the_signed_content_keeps_what_was_signed_after_the_capa_changes(ctx):
    to_implementing(ctx)
    sign_off = SignOff.objects.get()
    ctx.action = fresh(ctx.action)
    _w_update_action(ctx, ctx.agent)
    assert signoffs.intact(fresh(sign_off))
    assert signoffs.signed(fresh(sign_off))["record"]["actions"][0]["description"] == (
        "Retrain the receiving bench."
    )


def test_editing_an_open_action_needs_a_reason_and_waits_for_approval(ctx):
    to_implementing(ctx)
    ctx.action = fresh(ctx.action)
    with pytest.raises(ValidationError) as caught:
        capa_services.update_action(
            actor=ctx.agent,
            capa=cur(ctx),
            expected_revision=rev(ctx),
            action=ctx.action,
            kind="corrective",
            description="A wider retraining.",
            owner=ctx.tech,
            due_on=ctx.action.due_on,
            done_when=ctx.action.done_when,
            reason="",
        )
    assert "reason" in caught.value.message_dict
    updated = _w_update_action(ctx, ctx.agent)
    assert updated.state == "planned" and updated.approved_in is None
    assert cur(ctx).plan_changed is True


def test_editing_a_planned_action_records_the_reason(ctx):
    ctx.action = add(ctx)
    updated = capa_services.update_action(
        actor=ctx.agent,
        capa=cur(ctx),
        expected_revision=rev(ctx),
        action=ctx.action,
        kind="corrective",
        description="Another wording.",
        owner=ctx.tech,
        due_on=ctx.action.due_on,
        done_when=ctx.action.done_when,
        reason="Clarify which steps are covered.",
    )
    assert (
        AuditEvent.objects.get(action="capa_action.updated").reason
        == "Clarify which steps are covered."
    )
    assert updated.description == "Another wording."


def test_an_unchanged_action_is_not_saved(ctx):
    ctx.action = add(ctx)
    with pytest.raises(ValidationError):
        capa_services.update_action(
            actor=ctx.agent,
            capa=cur(ctx),
            expected_revision=rev(ctx),
            action=ctx.action,
            kind=ctx.action.kind,
            description=ctx.action.description,
            owner=ctx.action.owner,
            due_on=ctx.action.due_on,
            done_when=ctx.action.done_when,
            reason="Confirm wording.",
        )


def test_removing_an_open_action_keeps_it_and_the_next_approval_lists_it(ctx):
    to_implementing(ctx)
    first = fresh(ctx.action)
    second = add(ctx, description="Check the printer weekly.")
    removed = capa_services.remove_action(
        actor=ctx.agent,
        capa=cur(ctx),
        expected_revision=rev(ctx),
        action=first,
        reason="Replaced by a weekly check.",
    )
    assert removed.state == "removed" and removed.removed_after == 1
    assert removed.removed_by == ctx.agent and removed.removal_reason
    assert CapaAction.objects.filter(pk=first.pk).exists()
    assert cur(ctx).plan_changed is True
    submit(ctx)
    capa = approve(ctx)
    assert capa.approved_revision == 2
    approval = PlanApproval.objects.get(capa=capa, number=2)
    facts = signoffs.signed(SignOff.objects.get(pk=approval.sign_off_id))["record"]
    assert facts["plan_revision"] == 2
    assert [a["id"] for a in facts["actions"]] == [second.pk]
    assert [a["id"] for a in facts["removed_since_last_approval"]] == [first.pk]
    assert [p.number for p in PlanApproval.objects.filter(capa=capa)] == [1, 2]


def test_the_next_approval_after_that_does_not_list_the_removal_again(ctx):
    to_implementing(ctx)
    first = fresh(ctx.action)
    add(ctx, description="Check the printer weekly.")
    capa_services.remove_action(
        actor=ctx.agent, capa=cur(ctx), expected_revision=rev(ctx), action=first, reason="No."
    )
    submit(ctx)
    approve(ctx)
    add(ctx, description="A third action.")
    submit(ctx)
    capa = approve(ctx)
    approval = PlanApproval.objects.get(capa=capa, number=3)
    facts = signoffs.signed(SignOff.objects.get(pk=approval.sign_off_id))["record"]
    assert facts["removed_since_last_approval"] == []


def test_an_action_removed_before_the_first_approval_is_not_listed(ctx):
    investigate(ctx)
    gone = add(ctx, description="A first idea.")
    kept = add(ctx, description="The better idea.")
    removed = capa_services.remove_action(
        actor=ctx.agent, capa=cur(ctx), expected_revision=rev(ctx), action=gone, reason="Dropped."
    )
    assert removed.removed_after == 0
    submit(ctx)
    capa = approve(ctx)
    approval = PlanApproval.objects.get(capa=capa)
    facts = signoffs.signed(SignOff.objects.get(pk=approval.sign_off_id))["record"]
    assert [a["id"] for a in facts["actions"]] == [kept.pk]
    assert facts["removed_since_last_approval"] == []


def test_removing_needs_a_reason(ctx):
    ctx.action = add(ctx)
    with pytest.raises(ValidationError) as caught:
        capa_services.remove_action(
            actor=ctx.agent,
            capa=cur(ctx),
            expected_revision=rev(ctx),
            action=ctx.action,
            reason="",
        )
    assert "reason" in caught.value.message_dict


@names("call", ["update", "remove"])
def test_a_done_action_cannot_be_edited_or_removed(ctx, call):
    to_implementing(ctx)
    finish(ctx)
    ctx.action = fresh(ctx.action)
    before = (audit_count(), row(ctx.capa))
    with pytest.raises(ValidationError):
        {"update": _w_update_action, "remove": _w_remove_action}[call](ctx, ctx.lead)
    assert (audit_count(), row(ctx.capa)) == before
    assert fresh(ctx.action).state == "done"


def test_a_removed_action_cannot_be_removed_again(ctx):
    ctx.action = add(ctx)
    _w_remove_action(ctx, ctx.agent)
    with pytest.raises(ValidationError):
        _w_remove_action(ctx, ctx.agent)


def test_an_action_of_another_capa_is_not_found(ctx):
    other = capa_services.raise_capa(
        actor=ctx.lead, title="Other", problem="P", origin="trend", owner=ctx.agent
    )
    foreign = capa_services.add_action(
        reason="Address the cause found in the review.",
        actor=ctx.agent,
        capa=other,
        expected_revision=other.revision,
        kind="corrective",
        description="Elsewhere",
        owner=ctx.tech,
        due_on=TODAY(),
        done_when="Done",
    )
    ctx.action = foreign
    with pytest.raises(Http404):
        _w_remove_action(ctx, ctx.lead)


# ------------------------------------------------------------------------------ finishing actions


@names("actor_name", ["tech", "agent", "lead", "admin"])
def test_the_actions_person_the_owner_or_a_supervisor_finishes_it(ctx, actor_name):
    to_implementing(ctx)
    before = rev(ctx)
    done = finish(ctx, actor=getattr(ctx, actor_name), note="Retraining held.")
    assert done.state == "done" and done.finish_note == "Retraining held."
    assert done.finished_by == getattr(ctx, actor_name) and done.finished_at is not None
    assert rev(ctx) == before + 1


def test_others_cannot_finish_an_action(ctx):
    to_implementing(ctx)
    before = (audit_count(), row(ctx.capa), row(ctx.action))
    with pytest.raises(PermissionDenied):
        finish(ctx, actor=ctx.helper)
    assert (audit_count(), row(ctx.capa), row(ctx.action)) == before


def test_a_planned_action_is_not_finished(ctx):
    ctx.action = add(ctx)
    with pytest.raises(ValidationError, match="open action"):
        finish(ctx, actor=ctx.agent)


def test_a_done_action_is_not_finished_again(ctx):
    to_implementing(ctx)
    finish(ctx)
    with pytest.raises(ValidationError, match="open action"):
        finish(ctx)


def test_finishing_needs_a_note(ctx):
    to_implementing(ctx)
    with pytest.raises(ValidationError) as caught:
        finish(ctx, note="  ")
    assert "note" in caught.value.message_dict
    assert fresh(ctx.action).state == "open"


def test_an_action_is_finished_while_a_changed_plan_waits(ctx):
    to_implementing(ctx)
    other = add(ctx, description="A second action.")
    assert cur(ctx).plan_changed is True
    assert finish(ctx, action=fresh(ctx.action)).state == "done"
    assert fresh(other).state == "planned"


# ------------------------------------------------------------------------------ status


def test_the_status_moves_are_the_ones_listed():
    assert capa_services.STATUS_MOVES == {
        "open": ("investigating",),
        "investigating": ("open",),
        "implementing": ("effectiveness_check",),
        "effectiveness_check": ("implementing",),
    }


def test_open_and_investigating_move_both_ways(ctx):
    assert status(ctx, CapaStatus.INVESTIGATING).status == CapaStatus.INVESTIGATING
    assert status(ctx, CapaStatus.OPEN).status == CapaStatus.OPEN


@names("target", [s for s in CapaStatus.values if s != "investigating"])
def test_an_open_capa_moves_only_to_investigating(ctx, target):
    with pytest.raises(ValidationError) as caught:
        status(ctx, target)
    assert "status" in caught.value.message_dict
    assert cur(ctx).status == CapaStatus.OPEN


@names("target", CapaStatus.values)
def test_a_plan_waiting_for_approval_has_no_status_move(ctx, target):
    to_plan_approval(ctx)
    with pytest.raises(ValidationError):
        status(ctx, target)


@names("target", [s for s in CapaStatus.values if s != "effectiveness_check"])
def test_implementing_moves_only_to_the_effectiveness_check(ctx, target):
    to_implementing(ctx)
    with pytest.raises(ValidationError):
        status(ctx, target)


def test_implementing_moves_to_the_effectiveness_check_when_everything_is_done(ctx):
    to_implementing(ctx)
    finish(ctx)
    verify(ctx)
    assert status(ctx, CapaStatus.EFFECTIVENESS_CHECK).status == "effectiveness_check"


def test_unfinished_actions_block_the_effectiveness_check(ctx):
    to_implementing(ctx)
    with pytest.raises(ValidationError, match="Finish its open actions"):
        status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    assert cur(ctx).status == CapaStatus.IMPLEMENTING


def test_a_changed_plan_blocks_the_effectiveness_check(ctx):
    to_implementing(ctx)
    finish(ctx)
    extra = add(ctx, description="A second action.")
    capa_services.remove_action(
        actor=ctx.agent, capa=cur(ctx), expected_revision=rev(ctx), action=extra, reason="No."
    )
    assert cur(ctx).plan_changed is True
    with pytest.raises(ValidationError, match="not approved yet"):
        status(ctx, CapaStatus.EFFECTIVENESS_CHECK)


def test_leaving_the_effectiveness_check_clears_the_recorded_check(ctx):
    to_checked(ctx)
    assert cur(ctx).effectiveness == "effective"
    capa = status(ctx, CapaStatus.IMPLEMENTING)
    assert capa.status == CapaStatus.IMPLEMENTING
    assert capa.effectiveness == "" and capa.effectiveness_note == ""
    assert capa.effectiveness_checked_by is None and capa.effectiveness_checked_at is None
    event = AuditEvent.objects.get(action="capa.status_changed", before__effectiveness="effective")
    assert event.after["effectiveness"] == ""


# ------------------------------------------------------------------------------ effectiveness


@names("setup", [None, "implementing", "plan_approval"])
def test_the_check_is_recorded_only_in_the_effectiveness_check(ctx, setup):
    if setup == "implementing":
        to_implementing(ctx)
    elif setup == "plan_approval":
        to_plan_approval(ctx)
    with pytest.raises(ValidationError, match="Effectiveness check"):
        check(ctx)


def test_the_check_is_recorded(ctx):
    to_effectiveness(ctx)
    capa = check(ctx, "not_effective", "Errors continued.")
    assert capa.status == CapaStatus.IMPLEMENTING
    assert capa.effectiveness == "" and capa.effectiveness_note == ""
    recorded = capa.checks.get()
    assert (recorded.number, recorded.result) == (1, "not_effective")
    assert recorded.note == "Errors continued." and recorded.checked_by == ctx.agent
    assert recorded.checked_at is not None


@names("values, field", [({"result": "maybe"}, "result"), ({"note": " "}, "note")])
def test_the_check_is_validated(ctx, values, field):
    to_effectiveness(ctx)
    with pytest.raises(ValidationError) as caught:
        check(ctx, **values)
    assert field in caught.value.message_dict


# ------------------------------------------------------------------------------ closing


def test_a_supervisor_other_than_the_owner_closes(ctx):
    to_checked(ctx)
    capa = close(ctx, note="All checked.")
    assert capa.status == CapaStatus.CLOSED
    assert capa.closed_by == ctx.lead2 and capa.closed_at is not None
    assert capa.closure_note == "All checked."
    assert events("capa.closed") == 1


def test_an_admin_closes_as_a_supervisor(ctx):
    to_checked(ctx)
    assert close(ctx, actor=ctx.admin).closed_by == ctx.admin


@names("actor_name", ["agent", "tech", "helper"])
def test_only_a_supervisor_closes(ctx, actor_name):
    to_checked(ctx)
    with pytest.raises(PermissionDenied):
        close(ctx, actor=getattr(ctx, actor_name))
    assert cur(ctx).status == CapaStatus.EFFECTIVENESS_CHECK


def test_the_owner_does_not_close_even_as_a_supervisor(ctx):
    to_checked(ctx)
    _w_set_owner(ctx, ctx.lead)  # lead2 owns it now
    with pytest.raises(ValidationError, match="another supervisor"):
        close(ctx, actor=ctx.lead2)
    assert close(ctx, actor=ctx.lead).status == CapaStatus.CLOSED


def test_a_capa_without_an_owner_is_not_closed(ctx):
    capa = capa_services.raise_capa(actor=ctx.lead, title="T", problem="P", origin="trend")
    with pytest.raises(ValidationError, match="owner"):
        capa_services.close(
            actor=ctx.lead2, capa=capa, expected_revision=capa.revision, note="Closing."
        )


@names("setup", ["open", "implementing", "plan_approval"])
def test_a_capa_outside_the_effectiveness_check_is_not_closed(ctx, setup):
    if setup == "implementing":
        to_implementing(ctx)
    elif setup == "plan_approval":
        to_plan_approval(ctx)
    with pytest.raises(ValidationError, match="Effectiveness check first"):
        close(ctx)


def test_a_check_that_is_missing_blocks_closing(ctx):
    to_effectiveness(ctx)
    with pytest.raises(ValidationError, match="effective"):
        close(ctx)


def test_a_not_effective_check_blocks_closing(ctx):
    to_effectiveness(ctx)
    check(ctx, "not_effective", "Errors continued.")
    with pytest.raises(ValidationError, match="Effectiveness check"):
        close(ctx)


@names("what", ["open_action", "plan_changed"])
def test_unfinished_or_unapproved_work_blocks_closing(ctx, what):
    to_checked(ctx)
    if what == "open_action":
        CapaAction.objects.create(
            capa_id=ctx.capa.pk,
            kind="corrective",
            description="Late addition",
            owner=ctx.tech,
            due_on=TODAY(),
            done_when="Done",
            state="open",
            approved_in=1,
            created_by=ctx.lead,
        )
    else:
        Capa.objects.filter(pk=ctx.capa.pk).update(plan_changed=True)
    with pytest.raises(ValidationError, match="not finished or not approved"):
        close(ctx)


def test_a_closing_note_is_required(ctx):
    to_checked(ctx)
    with pytest.raises(ValidationError) as caught:
        close(ctx, note=" ")
    assert "note" in caught.value.message_dict
    assert cur(ctx).status == CapaStatus.EFFECTIVENESS_CHECK


def test_a_failed_close_changes_nothing(ctx):
    before = (audit_count(), row(ctx.capa))
    with pytest.raises(ValidationError):
        close(ctx)
    assert (audit_count(), row(ctx.capa)) == before


def test_the_database_refuses_a_closer_who_is_the_owner(ctx):
    with pytest.raises(IntegrityError), transaction.atomic():
        Capa.objects.filter(pk=ctx.capa.pk).update(
            status=CapaStatus.CLOSED, closed_by=ctx.agent, closed_at=timezone.now()
        )


# ------------------------------------------------------------------------------ reopening


def test_a_closed_capa_reopens_to_implementing_with_its_check_cleared(ctx):
    to_closed(ctx)
    capa = reopen(ctx, reason="The errors came back.")
    assert capa.status == CapaStatus.IMPLEMENTING
    assert capa.closed_at is None and capa.closed_by is None and capa.closure_note == ""
    assert capa.effectiveness == "" and capa.effectiveness_checked_by is None
    event = AuditEvent.objects.get(action="capa.reopened")
    assert event.reason == "The errors came back."
    assert event.before["status"] == "closed" and event.before["effectiveness"] == "effective"


def test_a_capa_never_approved_reopens_to_investigating(ctx):
    Capa.objects.filter(pk=ctx.capa.pk).update(
        status=CapaStatus.CLOSED,
        closed_by=ctx.lead2,
        closed_at=timezone.now(),
        closure_note="Closed for the test.",  # the database requires the closing note
    )
    assert reopen(ctx).status == CapaStatus.INVESTIGATING


def test_a_reopened_capa_changes_again(ctx):
    to_closed(ctx)
    reopen(ctx)
    assert _w_details(ctx, ctx.agent).title == "A new title"


@names("actor_name", ["agent", "tech"])
def test_only_a_supervisor_reopens(ctx, actor_name):
    to_closed(ctx)
    with pytest.raises(PermissionDenied):
        reopen(ctx, actor=getattr(ctx, actor_name))
    assert cur(ctx).status == CapaStatus.CLOSED


def test_reopening_needs_a_reason(ctx):
    to_closed(ctx)
    with pytest.raises(ValidationError) as caught:
        reopen(ctx, reason=" ")
    assert "reason" in caught.value.message_dict


def test_an_open_capa_is_not_reopened(ctx):
    with pytest.raises(ValidationError, match="not closed"):
        reopen(ctx)


# ------------------------------------------------------------------------------ links


def test_an_open_nonconformance_is_linked_and_needs_a_capa(ctx):
    nc = make_nc(ctx)
    capa_revision, nc_revision = rev(ctx), nc.revision
    link = capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=ctx.agent,
        capa=cur(ctx),
        expected_revision=capa_revision,
        nc=nc,
    )
    assert link.capa_id == ctx.capa.pk and link.nonconformance_id == nc.pk
    assert link.added_by == ctx.agent and link.removed_at is None
    assert decision(nc) == "needed"
    assert rev(ctx) == capa_revision + 1 and fresh(nc).revision == nc_revision + 1
    assert events("capa.nonconformance_linked") == 1
    assert events("nonconformance.capa_linked") == 1
    assert events("nonconformance.capa_decision_recorded") == 1


def test_linking_replaces_a_no_capa_decision(ctx):
    nc = ready_nc(ctx)
    no_capa(ctx, nc)
    assert decision(nc) == "not_needed"
    # Removing the decision's block: a CAPA linked from the CAPA's page replaces it.
    capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=ctx.agent,
        capa=cur(ctx),
        expected_revision=rev(ctx),
        nc=fresh(nc),
    )
    stored = NonconformanceCapaDecision.objects.get(pk=nc.pk)
    assert stored.decision == "needed" and stored.note == ""


def test_a_closed_nonconformance_is_linked_and_keeps_its_decision(ctx):
    nc = ready_nc(ctx)
    no_capa(ctx, nc)
    nc = close_nc(ctx, nc)
    capa_revision, nc_revision = rev(ctx), nc.revision
    link = capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=ctx.agent,
        capa=cur(ctx),
        expected_revision=capa_revision,
        nc=nc,
    )
    assert link.pk
    assert decision(nc) == "not_needed"
    assert rev(ctx) == capa_revision + 1 and fresh(nc).revision == nc_revision + 1
    assert fresh(nc).status == Status.CLOSED


def test_a_nonconformance_is_linked_once(ctx):
    link_nc(ctx)
    before = (audit_count(), row(ctx.capa), row(ctx.nc))
    with pytest.raises(ValidationError) as caught:
        capa_services.link_nonconformance(
            reason="The plan addresses this incident.",
            actor=ctx.agent,
            capa=cur(ctx),
            expected_revision=rev(ctx),
            nc=ctx.nc,
        )
    assert "number" in caught.value.message_dict
    assert (audit_count(), row(ctx.capa), row(ctx.nc)) == before


def test_a_removed_link_can_be_made_again(ctx):
    link_nc(ctx)
    _w_unlink(ctx, ctx.agent)
    again = capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=ctx.agent,
        capa=cur(ctx),
        expected_revision=rev(ctx),
        nc=ctx.nc,
    )
    assert again.pk != ctx.link.pk
    assert CapaLink.objects.filter(nonconformance=ctx.nc).count() == 2
    assert decision(ctx.nc) == "needed"


def test_linking_from_a_nonconformance(ctx):
    nc = make_nc(ctx)
    capa_revision = rev(ctx)
    link = capa_services.link_from_nonconformance(
        reason="The plan addresses this incident.",
        actor=ctx.agent,
        nc=nc,
        expected_revision=nc.revision,
        capa=ctx.capa,
    )
    assert link.capa_id == ctx.capa.pk
    assert decision(nc) == "needed"
    assert rev(ctx) == capa_revision + 1 and fresh(nc).revision == nc.revision + 1


def test_a_supervisor_links_from_a_nonconformance_they_do_not_own(ctx):
    nc = make_nc(ctx)
    assert capa_services.link_from_nonconformance(
        reason="The plan addresses this incident.",
        actor=ctx.lead,
        nc=nc,
        expected_revision=nc.revision,
        capa=ctx.capa,
    )


@names("actor_name", ["tech", "helper"])
def test_others_cannot_link_from_a_nonconformance(ctx, actor_name):
    nc = make_nc(ctx)
    with pytest.raises(PermissionDenied):
        capa_services.link_from_nonconformance(
            reason="The plan addresses this incident.",
            actor=getattr(ctx, actor_name),
            nc=nc,
            expected_revision=nc.revision,
            capa=ctx.capa,
        )
    assert CapaLink.objects.count() == 0


def test_linking_from_a_closed_nonconformance_is_refused(ctx):
    nc = ready_nc(ctx)
    no_capa(ctx, nc)
    nc = close_nc(ctx, nc)
    with pytest.raises(ValidationError):
        capa_services.link_from_nonconformance(
            reason="The plan addresses this incident.",
            actor=ctx.lead,
            nc=nc,
            expected_revision=nc.revision,
            capa=ctx.capa,
        )


def test_linking_from_a_nonconformance_refuses_a_stale_revision(ctx):
    nc = make_nc(ctx)
    with pytest.raises(ValidationError):
        capa_services.link_from_nonconformance(
            reason="The plan addresses this incident.",
            actor=ctx.lead,
            nc=nc,
            expected_revision=nc.revision - 1,
            capa=ctx.capa,
        )


def test_linking_to_a_closed_capa_is_refused(ctx):
    to_closed(ctx)
    nc = make_nc(ctx)
    with pytest.raises(ValidationError) as caught:
        capa_services.link_from_nonconformance(
            reason="The plan addresses this incident.",
            actor=ctx.lead,
            nc=nc,
            expected_revision=nc.revision,
            capa=ctx.capa,
        )
    assert "number" in caught.value.message_dict
    assert decision(nc) == ""


def test_linking_to_an_unknown_capa_is_refused(ctx):
    nc = make_nc(ctx)
    with pytest.raises(ValidationError) as caught:
        capa_services.link_from_nonconformance(
            reason="The plan addresses this incident.",
            actor=ctx.lead,
            nc=nc,
            expected_revision=nc.revision,
            capa=999999,
        )
    assert "number" in caught.value.message_dict


def test_unlinking_needs_a_reason_and_keeps_the_row(ctx):
    link_nc(ctx)
    with pytest.raises(ValidationError) as caught:
        capa_services.unlink_nonconformance(
            actor=ctx.agent, capa=cur(ctx), expected_revision=rev(ctx), link=ctx.link, reason=" "
        )
    assert "reason" in caught.value.message_dict
    capa_revision, nc_revision = rev(ctx), fresh(ctx.nc).revision
    removed = _w_unlink(ctx, ctx.agent)
    assert CapaLink.objects.filter(pk=ctx.link.pk).exists()
    assert removed.removed_at is not None and removed.removed_by == ctx.agent
    assert removed.removal_reason == "Linked by mistake."
    assert rev(ctx) == capa_revision + 1 and fresh(ctx.nc).revision == nc_revision + 1
    assert events("nonconformance.capa_unlinked") == 1


def test_unlinking_clears_the_decision_of_an_open_nonconformance_left_without_a_capa(ctx):
    link_nc(ctx)
    _w_unlink(ctx, ctx.agent)
    stored = NonconformanceCapaDecision.objects.get(pk=ctx.nc.pk)
    assert stored.decision == "" and stored.decided_by is None and stored.note == ""
    assert events("nonconformance.capa_decision_cleared") == 1


def test_unlinking_keeps_the_decision_while_another_capa_is_linked(ctx):
    link_nc(ctx)
    other = capa_services.raise_capa(
        actor=ctx.lead, title="Second", problem="P", origin="trend", owner=ctx.agent
    )
    capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=ctx.agent,
        capa=other,
        expected_revision=other.revision,
        nc=ctx.nc,
    )
    _w_unlink(ctx, ctx.agent)
    assert decision(ctx.nc) == "needed"
    assert events("nonconformance.capa_decision_cleared") == 0


def test_unlinking_a_closed_nonconformance_keeps_its_decision(ctx):
    nc = ready_nc(ctx)
    no_capa(ctx, nc)
    nc = close_nc(ctx, nc)
    ctx.nc = nc
    link = capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=ctx.agent,
        capa=cur(ctx),
        expected_revision=rev(ctx),
        nc=nc,
    )
    ctx.link = link
    _w_unlink(ctx, ctx.agent)
    assert decision(nc) == "not_needed"
    assert events("nonconformance.capa_decision_cleared") == 0


def test_a_removed_link_is_not_unlinked_again(ctx):
    link_nc(ctx)
    _w_unlink(ctx, ctx.agent)
    with pytest.raises(Http404):
        _w_unlink(ctx, ctx.agent)


# ------------------------------------------------------------------------------ the decision


def test_no_capa_is_refused_while_a_capa_is_linked(ctx):
    nc = make_nc(ctx)
    link_nc(ctx, nc)
    with pytest.raises(ValidationError, match="remove it from that CAPA first"):
        no_capa(ctx, fresh(nc))
    assert decision(nc) == "needed"


def test_no_capa_is_recorded_after_unlinking(ctx):
    link_nc(ctx)
    _w_unlink(ctx, ctx.agent)
    stored = no_capa(ctx, ctx.nc)
    assert stored.decision == "not_needed" and stored.decided_by == ctx.lead
    assert events("nonconformance.capa_decision_recorded") == 2


def test_recording_no_capa_advances_the_nonconformance_revision(ctx):
    nc = make_nc(ctx)
    no_capa(ctx, nc)
    assert fresh(nc).revision == nc.revision + 1


def test_no_capa_needs_a_reason(ctx):
    nc = make_nc(ctx)
    with pytest.raises(ValidationError) as caught:
        no_capa(ctx, nc, note=" ")
    assert "note" in caught.value.message_dict


def test_the_same_no_capa_decision_is_not_recorded_twice(ctx):
    nc = make_nc(ctx)
    no_capa(ctx, nc)
    with pytest.raises(ValidationError):
        no_capa(ctx, nc)


def test_the_nonconformance_owner_records_no_capa_and_others_do_not(ctx):
    nc = make_nc(ctx)
    for actor in (ctx.tech, ctx.helper):
        with pytest.raises(PermissionDenied):
            no_capa(ctx, nc, actor=actor)
    assert no_capa(ctx, nc, actor=ctx.agent).decision == "not_needed"


def test_no_capa_is_not_recorded_on_a_closed_nonconformance(ctx):
    nc = ready_nc(ctx)
    no_capa(ctx, nc)
    nc = close_nc(ctx, nc)
    with pytest.raises(ValidationError):
        no_capa(ctx, nc, note="Another reason.")


def test_a_nonconformance_is_not_closed_without_a_capa_decision(ctx):
    nc = ready_nc(ctx)
    with pytest.raises(ValidationError, match="Record whether a CAPA is needed first"):
        close_nc(ctx, nc)
    assert fresh(nc).status == Status.VERIFICATION


def test_a_nonconformance_closes_after_no_capa_is_recorded(ctx):
    nc = ready_nc(ctx)
    no_capa(ctx, nc)
    assert close_nc(ctx, nc).status == Status.CLOSED


def test_a_nonconformance_closes_once_a_capa_is_linked(ctx):
    nc = ready_nc(ctx)
    link_nc(ctx, nc)
    assert close_nc(ctx, nc).status == Status.CLOSED


def test_a_cleared_decision_blocks_closing_again(ctx):
    nc = ready_nc(ctx)
    link_nc(ctx, nc)
    _w_unlink(ctx, ctx.agent)
    with pytest.raises(ValidationError, match="Record whether a CAPA is needed first"):
        close_nc(ctx, nc)


def test_the_close_refusal_reads_the_decision(ctx):
    nc = ready_nc(ctx)
    assert services.close_refusal(ctx.lead2, nc, 0) == "Record whether a CAPA is needed first."
    no_capa(ctx, nc)
    assert services.close_refusal(ctx.lead2, fresh(nc), 0) == ""


# ------------------------------------------------------------------------------ the triggers


def test_a_capa_link_cannot_be_deleted(ctx):
    link = link_nc(ctx)
    with pytest.raises(DatabaseError), transaction.atomic():
        CapaLink.objects.filter(pk=link.pk).delete()
    assert CapaLink.objects.filter(pk=link.pk).exists()


def test_a_removed_capa_link_cannot_be_deleted(ctx):
    link = link_nc(ctx)
    _w_unlink(ctx, ctx.agent)
    with pytest.raises(DatabaseError), transaction.atomic():
        CapaLink.objects.filter(pk=link.pk).delete()


@names("changes", [{"added_by": "tech"}, {"added_at": "now"}, {"nonconformance": "other"}])
def test_a_capa_link_is_not_updated_except_by_its_first_removal(ctx, changes):
    link = link_nc(ctx)
    values = {
        key: {"tech": ctx.tech, "now": timezone.now(), "other": make_nc(ctx)}[value]
        for key, value in changes.items()
    }
    with pytest.raises(DatabaseError), transaction.atomic():
        CapaLink.objects.filter(pk=link.pk).update(**values)


def test_a_capa_link_is_not_removed_twice(ctx):
    link = link_nc(ctx)
    _w_unlink(ctx, ctx.agent)
    with pytest.raises(DatabaseError), transaction.atomic():
        CapaLink.objects.filter(pk=link.pk).update(removal_reason="Another reason.")
    with pytest.raises(DatabaseError), transaction.atomic():
        CapaLink.objects.filter(pk=link.pk).update(removed_at=timezone.now())


@names("changes", [{"number": 7}, {"sign_off_id": 424242}])
def test_a_plan_approval_is_never_updated(ctx, changes):
    to_implementing(ctx)
    approval = PlanApproval.objects.get()
    with pytest.raises(DatabaseError), transaction.atomic():
        PlanApproval.objects.filter(pk=approval.pk).update(**changes)
    assert row(approval) == row(PlanApproval.objects.get())


def test_a_plan_approval_is_never_deleted(ctx):
    to_implementing(ctx)
    approval = PlanApproval.objects.get()
    with pytest.raises(DatabaseError), transaction.atomic():
        PlanApproval.objects.filter(pk=approval.pk).delete()
    assert PlanApproval.objects.count() == 1


# ------------------------------------------------------------------------------ the lists


def save_lists(c, levels="", methods="", actor=None, revision=None):
    current = capa_services.current_settings()  # revision 1 until the first save
    return capa_services.save_settings(
        reason="Align the lists with the revised procedure.",
        actor=actor or c.lead,
        expected_revision=current.revision if revision is None else revision,
        risk_levels=levels,
        root_cause_methods=methods,
    )


def test_a_supervisor_saves_the_lists(ctx):
    saved = save_lists(ctx, "Low\nHigh", "5 Whys\nFishbone")
    assert saved.risk_levels == ["Low", "High"]
    assert saved.root_cause_methods == ["5 Whys", "Fishbone"]
    assert saved.revision == 2 and saved.updated_by == ctx.lead
    event = AuditEvent.objects.get(action="capa.settings_changed")
    assert event.before == {
        "risk_levels": [],
        "root_cause_methods": [],
        "recurrence_watch_days": None,
    }
    assert event.after["risk_levels"] == ["Low", "High"]
    assert event.after["recurrence_watch_days"] is None
    assert capa_services.current_settings().risk_levels == ["Low", "High"]


def test_an_admin_saves_the_lists(ctx):
    assert save_lists(ctx, "Low", actor=ctx.admin).updated_by == ctx.admin


@names("actor_name", ["agent", "tech", "helper", "no_role", "portal"])
def test_only_a_supervisor_saves_the_lists(ctx, actor_name):
    with pytest.raises(PermissionDenied):
        save_lists(ctx, "Low", actor=getattr(ctx, actor_name))
    assert CapaSettings.objects.filter(risk_levels=["Low"]).count() == 0


def test_the_lists_are_never_saved_while_the_module_is_off(ctx):
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    with pytest.raises(ModuleOff):
        save_lists(ctx, "Low")


def test_a_stale_lists_revision_is_refused(ctx):
    save_lists(ctx, "Low")
    with pytest.raises(ValidationError, match="changed after you opened"):
        save_lists(ctx, "Low\nHigh", revision=1)
    with pytest.raises(ValidationError, match="changed after you opened"):
        capa_services.save_settings(
            reason="Align the lists with the revised procedure.",
            actor=ctx.lead,
            expected_revision=None,
            risk_levels="A",
            root_cause_methods="",
        )
    assert capa_services.current_settings().risk_levels == ["Low"]


def test_entries_are_trimmed_and_blank_lines_dropped(ctx):
    saved = save_lists(ctx, "  Low  \n\n   \nVery   high\n", "\n 5 Whys \n")
    assert saved.risk_levels == ["Low", "Very high"]
    assert saved.root_cause_methods == ["5 Whys"]


def test_the_order_of_the_entries_is_kept(ctx):
    assert save_lists(ctx, "Zeta\nAlpha\nMid").risk_levels == ["Zeta", "Alpha", "Mid"]


@names("lines", ["Low\nlow", "Low\n  LOW  ", "Low\nLow"])
def test_duplicates_are_refused_case_insensitively(ctx, lines):
    with pytest.raises(ValidationError) as caught:
        save_lists(ctx, lines)
    assert "risk_levels" in caught.value.message_dict
    with pytest.raises(ValidationError) as caught:
        save_lists(ctx, "", lines)
    assert "root_cause_methods" in caught.value.message_dict


def test_an_entry_of_eighty_characters_is_saved_and_a_longer_one_refused(ctx):
    assert save_lists(ctx, "x" * 80).risk_levels == ["x" * 80]
    with pytest.raises(ValidationError) as caught:
        save_lists(ctx, "x" * 81)
    assert "risk_levels" in caught.value.message_dict


def test_thirty_entries_are_saved_and_thirty_one_refused(ctx):
    assert len(save_lists(ctx, "\n".join(f"Level {n}" for n in range(30))).risk_levels) == 30
    with pytest.raises(ValidationError) as caught:
        save_lists(ctx, "\n".join(f"Level {n}" for n in range(31)))
    assert "risk_levels" in caught.value.message_dict


def test_saving_the_same_lists_is_refused(ctx):
    save_lists(ctx, "Low\nHigh", "5 Whys")
    with pytest.raises(ValidationError, match="Change at least one entry"):
        save_lists(ctx, " Low \nHigh\n", "5 Whys")
    assert capa_services.current_settings().revision == 2  # unsaved lists are revision 1


def test_saving_empty_lists_the_first_time_is_not_a_change(ctx):
    with pytest.raises(ValidationError, match="Change at least one entry"):
        save_lists(ctx, "", "")


def test_each_save_advances_the_lists_revision_by_one(ctx):
    save_lists(ctx, "Low")
    save_lists(ctx, "Low\nHigh")
    assert capa_services.current_settings().revision == 3  # unsaved lists are revision 1


# ------------------------------------------------------------------------------ the investigation


def investigation(c, actor=None, **values):
    base = {
        "extent": "",
        "risk_level": "",
        "risk_reasoning": "",
        "root_cause": "Labels were printed from a stale list.",
        "root_cause_method": "",
    }
    base.update(values)
    return capa_services.record_investigation(
        reason="Record the findings of the review.",
        actor=actor or c.agent,
        capa=cur(c),
        expected_revision=rev(c),
        **base,
    )


def test_the_investigation_accepts_a_level_and_method_from_the_lists(ctx):
    save_lists(ctx, "Low\nHigh", "5 Whys\nFishbone")
    capa = investigation(ctx, risk_level="High", root_cause_method="5 Whys")
    assert capa.risk_level == "High" and capa.root_cause_method == "5 Whys"


@names(
    "values, field",
    [
        ({"risk_level": "Severe"}, "risk_level"),
        ({"root_cause_method": "Guessing"}, "root_cause_method"),
    ],
)
def test_the_investigation_refuses_a_value_not_in_the_lists(ctx, values, field):
    save_lists(ctx, "Low\nHigh", "5 Whys")
    with pytest.raises(ValidationError) as caught:
        investigation(ctx, **values)
    assert field in caught.value.message_dict


@names(
    "values, field",
    [({"risk_level": "Low"}, "risk_level"), ({"root_cause_method": "5 Whys"}, "root_cause_method")],
)
def test_every_value_is_refused_while_the_lists_are_empty(ctx, values, field):
    with pytest.raises(ValidationError) as caught:
        investigation(ctx, **values)
    assert field in caught.value.message_dict


def test_a_stored_value_removed_from_the_list_is_kept_when_posted_unchanged(ctx):
    save_lists(ctx, "Low\nHigh", "5 Whys\nFishbone")
    investigation(ctx, risk_level="High", root_cause_method="Fishbone")
    save_lists(ctx, "Low", "5 Whys")
    capa = investigation(
        ctx, risk_level="High", root_cause_method="Fishbone", root_cause="A refined cause."
    )
    assert capa.risk_level == "High" and capa.root_cause_method == "Fishbone"
    assert capa.root_cause == "A refined cause."


def test_a_removed_value_cannot_be_replaced_by_another_one_not_in_the_list(ctx):
    save_lists(ctx, "Low\nHigh")
    investigation(ctx, risk_level="High")
    save_lists(ctx, "Low")
    with pytest.raises(ValidationError) as caught:
        investigation(ctx, risk_level="Severe")
    assert "risk_level" in caught.value.message_dict


def test_a_value_removed_from_the_list_can_be_cleared(ctx):
    save_lists(ctx, "Low\nHigh")
    investigation(ctx, risk_level="High")
    save_lists(ctx, "Low")
    assert investigation(ctx, risk_level="").risk_level == ""


def test_the_investigation_needs_a_change(ctx):
    investigation(ctx)
    with pytest.raises(ValidationError, match="Change at least one detail"):
        investigation(ctx)


def test_the_investigation_keeps_its_fields_and_audits_the_values(ctx):
    capa = investigation(ctx, extent="Two benches.", risk_reasoning="Unlikely to reach a result.")
    assert capa.extent == "Two benches." and capa.risk_reasoning
    event = AuditEvent.objects.get(action="capa.investigation_recorded")
    assert event.before["root_cause"] == "" and event.after["extent"] == "Two benches."
