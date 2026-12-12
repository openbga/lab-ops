"""An approved software plan with a single requirement to check in the lab."""

from django.contrib.auth.models import Permission

from accounts.roles import VALIDATION_PLAN_CAPABILITY
from core.models import LabModule
from labeval import plans, register
from labeval.models import Requirement


def approve(actor, plan):
    system = plan.version.system
    system.refresh_from_db()
    return plans.approve_plan(
        actor=actor,
        pk=system.pk,
        revision=system.revision,
        version_pk=plan.version_id,
        plan_pk=plan.pk,
        password_hash=actor.password,
        shown=plans.signing_key(actor, plan),
        reason="The plan covers the calendar’s intended use.",
    )


def approved(actor):
    LabModule.objects.create(key="labeval", is_enabled=True)
    actor.user_permissions.add(Permission.objects.get(codename=VALIDATION_PLAN_CAPABILITY))
    level = register.add_risk_level(actor=actor, name="Local review", rank=1)
    system = register.register_system(
        actor=actor,
        name="Calendar export",
        owner=actor,
        label="2.0",
        supplier="Scheduling team",
        configuration="Monthly",
        intended_use="Print duty sheets",
        risk_level=level,
        risk_reason="Staff compare copies",
    )
    args = dict(actor=actor, pk=system.pk, version_pk=system.candidate.pk)
    plan = plans.start_plan(**args, revision=system.revision, reason="Plan the calendar checks.")
    system.refresh_from_db()
    plans.add_requirement(
        **args,
        revision=system.revision,
        plan_pk=plan.pk,
        description="Includes weekends",
        risk_level=level,
        method=Requirement.Method.TEST,
        reason="The duty schedule includes weekends.",
    )
    plan.refresh_from_db()
    return approve(actor, plan)
