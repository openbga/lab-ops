"""A fourth demonstration CAPA, with an action to verify and a change to approve."""

from datetime import timedelta

from desk.story import LEAD, TECH
from nonconformance import capa_services
from nonconformance.seed import _capa_step, _Clock, _day


def seed_decisions(users, now):
    """Called only while creating the example CAPAs, after the recurrence story."""
    clock = _Clock(now - timedelta(days=10), now)
    lead, owner, worker = users[LEAD], users["demo_admin"], users[TECH]
    capa = _capa_step(
        clock,
        capa_services.raise_capa,
        actor=owner,
        title="Keep the weekend handover rota current",
        problem="The weekend rota still lists the previous shift lead.",
        origin="other",
        owner=owner,
    )

    def step(function, *, actor=owner, **kwargs):
        return _capa_step(clock, function, minutes=30, actor=actor, capa=capa, **kwargs)

    step(
        capa_services.record_investigation,
        reason="Identify why the posted rota differs.",
        extent="Compared the posted and approved rotas.",
        risk_level="",
        risk_reasoning="",
        root_cause="The handover checklist omits staff changes.",
        root_cause_method="",
    )
    action = step(
        capa_services.add_action,
        reason="Prevent another missed update.",
        kind="corrective",
        description="Add a check for staff changes to the handover checklist.",
        owner=worker,
        due_on=_day(now),
        done_when="The revised checklist is in use.",
    )
    check_from = _day(now + timedelta(days=30))
    step(
        capa_services.plan_check,
        reason="Verify the checklist is working.",
        check_plan="Check the posted rota against the next approved rota.",
        check_from=check_from,
    )
    step(capa_services.submit_plan, note="The revised checklist is ready for review.")
    step(capa_services.approve_plan, reason="The proposed actions address the cause.", actor=lead)
    step(
        capa_services.finish_action,
        actor=worker,
        action=action,
        note="The new checklist was used at this weekend's handover.",
    )
    step(
        capa_services.plan_check,
        check_plan="Compare four consecutive weekend rotas with their approved copies.",
        check_from=check_from,
        reason="One weekend may miss a change of shift lead.",
    )
    step(capa_services.submit_plan, note="The revised checklist is ready for review.")
