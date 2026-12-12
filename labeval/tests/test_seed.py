"""The demonstration leaves verifiable releases and a plan staff can explore."""

from datetime import date, datetime

import pytest
from django.contrib.auth.models import Group, Permission
from django.utils import timezone

from accounts.models import User
from accounts.roles import SOFTWARE_RELEASE_CAPABILITY, VALIDATION_PLAN_CAPABILITY
from core import modules
from core.models import AuditEvent, SignOff
from core.seeding import SeedContext
from desk.story import LEAD, TECH
from labeval import history, plans, register, release
from labeval.common import MODULE
from labeval.models import RiskLevel, SoftwareSystem, ValidationEvidence
from labeval.seed import seed_records

pytestmark = pytest.mark.django_db
PASSWORD = "synthetic-accounts-for-labeval-tests"


@pytest.fixture
def demo_staff():
    def account(username, role):
        user = User.objects.create_user(username, f"{username}@example.invalid", PASSWORD)
        user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    admin = account("demo_admin", "admin")
    supervisor = account(LEAD, "supervisor")
    owner = account(TECH, "technical")
    modules.set_enabled(
        actor=admin, key=MODULE, enabled=True, expected_revision=0, reason="Synthetic demo setup"
    )
    permissions = Permission.objects.filter(
        content_type__app_label="accounts",
        content_type__model="user",
        codename__in=[VALIDATION_PLAN_CAPABILITY, SOFTWARE_RELEASE_CAPABILITY],
    )
    supervisor.user_permissions.add(*permissions)
    return supervisor, owner


def test_seed_records_approved_examples_and_an_open_plan_once(demo_staff, monkeypatch):
    supervisor, owner = demo_staff
    ctx = SeedContext(password=PASSWORD, fresh_demo=True)
    now = timezone.make_aware(datetime(2024, 4, 4, 12), timezone.get_default_timezone())
    monkeypatch.setattr(timezone, "now", lambda: now)
    seed_records(ctx)

    rota = SoftwareSystem.objects.get(name="Example staff rota export")
    orders = SoftwareSystem.objects.get(name="Example office supply order summary")
    for system in (rota, orders):
        assert system.created_by == supervisor and system.owner == owner
        version = system.approved
        assert version is not None and system.candidate is None
        plan = plans.approved_plan(version)
        assert plan is not None and plan.sign_off.signed_by == supervisor
        test = plan.tests.get()
        assert test.requirements.get() == plan.requirements.get()
        run = test.runs.get()
        assert run.passed and run.ran_by == owner
        assert run.actual.startswith("Simulated result:")
        decision = release.approved_decision(version)
        assert decision.owner_sign_off.signed_by == owner
        assert decision.quality_sign_off.signed_by == supervisor
    assert SignOff.objects.filter(version=2, origin="internal", factors=[]).count() == 6
    assert not ValidationEvidence.objects.exists()

    assert history.review_due_on(rota) == date(2024, 4, 15)
    # First approval was January 30. The next month ends on leap day.
    assert history.review_due_on(orders) == date(2024, 2, 29)
    assert list(history.review_schedule(owner, due="soon", mine=True)) == [rota]
    assert list(history.review_schedule(owner, due="overdue", mine=True)) == [orders]

    attendance = SoftwareSystem.objects.get(name="Example training attendance export")
    assert attendance.candidate is not None and attendance.approved is None
    draft = plans.latest_plan(attendance.candidate)
    assert draft.requirements.count() == 1 and not draft.is_approved
    assert not draft.tests.exists()

    events = AuditEvent.objects.filter(action__startswith="labeval.").order_by("pk")
    assert events.filter(action="labeval.run_recorded", actor=owner).exists()
    event_ids = list(events.values_list("pk", flat=True))
    signature_ids = list(SignOff.objects.order_by("pk").values_list("pk", flat=True))
    seed_records(ctx)
    assert SoftwareSystem.objects.count() == 3
    assert list(events.values_list("pk", flat=True)) == event_ids
    assert list(SignOff.objects.order_by("pk").values_list("pk", flat=True)) == signature_ids


def test_seed_skips_an_older_demo_even_if_the_register_is_empty(demo_staff):
    seed_records(SeedContext(password=PASSWORD, fresh_demo=False))
    assert not RiskLevel.objects.exists()
    assert not SoftwareSystem.objects.exists()
    assert not SignOff.objects.exists()


def test_seed_preserves_an_existing_risk_scale(demo_staff):
    supervisor, _ = demo_staff
    level = register.add_risk_level(actor=supervisor, name="Local assessment", rank=1)
    seed_records(SeedContext(password=PASSWORD, fresh_demo=True))
    assert list(RiskLevel.objects.all()) == [level]
    assert not SoftwareSystem.objects.exists()
