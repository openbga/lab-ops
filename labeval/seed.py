"""Synthetic software records for a new demonstration laboratory."""

from datetime import timedelta

from django.contrib.auth.models import Permission
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from accounts.roles import SOFTWARE_RELEASE_CAPABILITY, VALIDATION_PLAN_CAPABILITY
from core import modules
from core.audit import record_event
from core.models import LabModule
from desk.story import LEAD, TECH
from nonconformance.seed import happened_at

from . import history, plans, register, release, testing
from .common import MODULE
from .models import ReleaseDecision, Requirement, RiskLevel, SoftwareSystem, ValidationTest

APPROVER = LEAD
APPROVER_CAPABILITIES = (VALIDATION_PLAN_CAPABILITY, SOFTWARE_RELEASE_CAPABILITY)


@transaction.atomic
def seed_setup(ctx):
    """Only a newly created, empty demonstration gets software policy or signing grants."""
    if not ctx.fresh_demo or LabModule.objects.filter(key=MODULE).exists():
        return
    admin = User.objects.get(username="demo_admin")
    modules.set_enabled(
        actor=admin,
        key=MODULE,
        enabled=True,
        expected_revision=0,
        reason="Show the demonstration laboratory's software register.",
    )
    signer = User.objects.get(username=APPROVER)
    for code in APPROVER_CAPABILITIES:
        permission = Permission.objects.get(
            codename=code, content_type__app_label="accounts", content_type__model="user"
        )
        if signer.user_permissions.filter(pk=permission.pk).exists():
            continue
        signer.user_permissions.add(permission)
        record_event(
            actor=admin,
            action="account.capability_granted",
            obj=signer,
            after={"capability": code},
            reason="The demonstration supervisor signs example software decisions.",
        )


def _version_work(version, actor):
    system = version.system
    system.refresh_from_db(fields=["revision"])
    return dict(actor=actor, pk=system.pk, revision=system.revision, version_pk=version.pk)


def _draft_plan(version, owner, *, approach, requirement):
    plan = plans.start_plan(
        **_version_work(version, owner),
        approach=approach,
        reason="Set out the checks for this example version.",
    )
    item = plans.add_requirement(
        **_version_work(version, owner),
        plan_pk=plan.pk,
        description=requirement,
        risk_level=version.risk_level,
        method=Requirement.Method.TEST,
        reason="Record the behavior the example software must preserve.",
    )
    return plan, item


def _seed_approved(
    supervisor,
    owner,
    level,
    approved_at,
    *,
    system_details,
    review_reason,
    approach,
    requirement,
    test_details,
    actual,
    release_reason,
):
    with happened_at(approved_at - timedelta(days=3)):
        system = register.register_system(
            actor=supervisor,
            owner=owner,
            label="1.0",
            supplier="Example Laboratory Administration",
            risk_level=level,
            **system_details,
        )
        history.set_interval(
            actor=supervisor,
            pk=system.pk,
            revision=system.revision,
            review_months=1,
            reason=review_reason,
        )
    version = system.candidate
    with happened_at(approved_at - timedelta(days=2)):
        plan, item = _draft_plan(version, owner, approach=approach, requirement=requirement)
        plans.approve_plan(
            **_version_work(version, supervisor),
            plan_pk=plan.pk,
            password_hash=supervisor.password,
            shown=plans.signing_key(supervisor, plan),
            reason="The proposed check covers the intended use in this example.",
        )
    with happened_at(approved_at - timedelta(days=1)):
        check = testing.add_test(
            **_version_work(version, owner),
            plan_pk=plan.pk,
            kind=ValidationTest.Kind.SCRIPTED,
            requirements=[item],
            reason="Exercise the planned check using fictional records.",
            **test_details,
        )
        testing.record_run(
            **_version_work(version, owner),
            plan_pk=plan.pk,
            test_pk=check.pk,
            passed=True,
            actual=f"Simulated result: {actual}",
            reason="Record the result of the example script.",
        )
    with happened_at(approved_at):
        decision = release.sign_release(
            **_version_work(version, owner),
            capacity=ReleaseDecision.Capacity.OWNER,
            shown=release.signing_key(owner, version),
            password_hash=owner.password,
            outcome=ReleaseDecision.Outcome.APPROVED,
            reason=release_reason,
        )
        release.sign_release(
            **_version_work(version, supervisor),
            capacity=ReleaseDecision.Capacity.QUALITY,
            shown=release.signing_key(supervisor, version, decision),
            password_hash=supervisor.password,
            decision_pk=decision.pk,
        )


def _seed_rota(supervisor, owner, level, approved_at):
    _seed_approved(
        supervisor,
        owner,
        level,
        approved_at,
        system_details={
            "name": "Example staff rota export",
            "intended_use": "Print a weekly desk rota from fictional shifts in the demonstration.",
            "configuration": "A4 landscape, Monday through Sunday, 24-hour local times.",
            "connections": "Standalone export of the example rota.",
            "risk_reason": "A missing shift could leave the example desk unstaffed.",
        },
        review_reason="Review the print layout and compare a sample rota after the first month.",
        approach="Compare the printed export with a seven-day rota of fictional shifts.",
        requirement=(
            "The selected week's export includes every scheduled shift with the same day "
            "and start time, including weekend shifts."
        ),
        test_details={
            "title": "Print the weekly rota including the weekend",
            "steps": (
                "1. Open the fictional rota with shifts on Monday at 08:00, Saturday at 09:00 "
                "and Sunday at 10:00.\n"
                "2. Export the selected week and open the print preview.\n"
                "3. Compare the days and start times in the preview with the sample rota."
            ),
            "expected": "The preview lists Monday 08:00, Saturday 09:00 and Sunday 10:00.",
        },
        actual=(
            "the print preview listed exactly the three sample shifts. "
            "Monday 08:00, Saturday 09:00 and Sunday 10:00 matched the fictional rota."
        ),
        release_reason="The simulated print check met the requirement for the demonstration rota.",
    )


def _seed_order_summary(supervisor, owner, level, approved_at):
    _seed_approved(
        supervisor,
        owner,
        level,
        approved_at,
        system_details={
            "name": "Example office supply order summary",
            "intended_use": "Consolidate fictional stationery requests for an office order.",
            "configuration": "Group submitted requests by item code and report whole pack counts.",
            "connections": "Standalone summary of the example office supply request list.",
            "risk_reason": "Counting cancelled requests could overstate the demo order quantities.",
        },
        review_reason="Repeat the sample totals check after one month of example orders.",
        approach="Compare the order summary with stationery requests counted by hand.",
        requirement=(
            "The summary adds the pack counts for submitted requests with the same item code "
            "and excludes cancelled requests."
        ),
        test_details={
            "title": "Combine two submitted requests and exclude a cancelled request",
            "steps": (
                "1. Open the fictional request list with submitted requests for two and three "
                "packs of NOTE-A5 and a cancelled request for four packs.\n"
                "2. Generate the order summary.\n"
                "3. Compare the NOTE-A5 line with the two submitted requests."
            ),
            "expected": "NOTE-A5 appears once with five packs.",
        },
        actual="NOTE-A5 appeared once with five packs. The cancelled four packs were excluded.",
        release_reason="The simulated totals check met the requirement for the example order.",
    )


def _seed_attendance(supervisor, owner, level, started_at):
    with happened_at(started_at):
        system = register.register_system(
            actor=supervisor,
            name="Example training attendance export",
            owner=owner,
            label="0.9",
            supplier="Example Laboratory Administration",
            intended_use="Count attendance at fictional staff workshops in the demonstration.",
            configuration="CSV with one row per attendee in a selected session.",
            connections="Standalone export of the example workshop list.",
            risk_level=level,
            risk_reason="Duplicate rows could overstate attendance for the sample workshop.",
        )
        _draft_plan(
            system.candidate,
            owner,
            approach="Compare an exported attendee list with a small set of fictional bookings.",
            requirement=(
                "The export includes each attendee marked present for the selected session "
                "exactly once and excludes cancelled bookings."
            ),
        )


@transaction.atomic
def seed_records(ctx):
    """Seed two approved systems with reviews due and an attendance export in draft."""
    if not ctx.fresh_demo or SoftwareSystem.objects.exists() or RiskLevel.objects.exists():
        return
    supervisor = User.objects.get(username=LEAD)
    owner = User.objects.get(username=TECH)
    now = timezone.now()
    oldest_approval = now - timedelta(days=65)
    with happened_at(oldest_approval - timedelta(days=4)):
        level = register.add_risk_level(
            actor=supervisor,
            name="Administrative use",
            rank=1,
            description="Example classification for standalone staff administration tools.",
        )
    _seed_order_summary(supervisor, owner, level, oldest_approval)
    _seed_rota(supervisor, owner, level, now - timedelta(days=20))
    _seed_attendance(supervisor, owner, level, now - timedelta(days=2))
