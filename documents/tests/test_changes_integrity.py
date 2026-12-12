"""PostgreSQL enforces the draft sequence, immutable signed work and terminal states."""

from importlib import import_module

import pytest
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from core.history_integrity import check_history
from core.models import LabModule
from documents.changes import selectors, services
from documents.changes.models import ChangePlan, ChangeRecord, ChangeState, TrainingNeed

from .test_changes_services import approve, closure, proposal, session

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


def check_revision():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS change_record_revision IMMEDIATE")


def test_no_late_work_and_no_rewriting_plans_or_draft_identity(lead, admin):
    LabModule.objects.create(key="training", is_enabled=True)
    change = services.create(actor=lead, **proposal(admin, training_topics=["Dispatch"]))
    plan = selectors.current_plan(change)
    with pytest.raises(DatabaseError), transaction.atomic():
        change.plans.update(rationale="Replacement")
    with pytest.raises(DatabaseError), transaction.atomic():
        TrainingNeed.objects.create(plan=plan, topic="Late addition")
    with pytest.raises(DatabaseError), transaction.atomic():
        plan.training.all().delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        ChangePlan.objects.create(record=change, created_by=lead, number=2, **proposal(admin))
    for fields in ({"created_by": admin, "revision": 2}, {"revision": 3}, {"state": "closed"}):
        with pytest.raises(DatabaseError), transaction.atomic():
            ChangeRecord.objects.filter(pk=change.pk).update(**fields)
    with pytest.raises(DatabaseError, match="Missing change history"), transaction.atomic():
        ChangeRecord.objects.filter(pk=change.pk).update(revision=2)
        check_revision()
    assert change.plans.count() == 1
    assert check_history().passed


def test_no_substitution_or_removal_of_an_approval(lead, admin):
    first = approve(services.create(actor=lead, **proposal(admin)), admin)
    second = services.create(actor=lead, **proposal(admin))
    with pytest.raises(DatabaseError, match="named approval"), transaction.atomic():
        ChangeRecord.objects.filter(pk=second.pk).update(
            revision=2, state=ChangeState.APPROVED, approval=first.approval
        )
    with pytest.raises(DatabaseError, match="preserved"), transaction.atomic():
        ChangeRecord.objects.filter(pk=first.pk).update(
            revision=3,
            state=ChangeState.WITHDRAWN,
            approval=None,
            withdrawn_by=lead,
            withdrawn_at=timezone.now(),
            withdrawal_reason="Desk closed.",
        )
    withdrawn = services.withdraw(
        actor=admin, change=second, expected_revision=1, reason="Same plan."
    )
    with pytest.raises(DatabaseError), transaction.atomic():
        ChangeRecord.objects.filter(pk=withdrawn.pk).update(revision=3, state=ChangeState.DRAFT)
    check_revision()


def test_no_early_or_replaced_evidence_and_no_reversal_over_history(lead, admin, tech):
    LabModule.objects.create(key="training", is_enabled=True)
    completed = session(lead, tech)
    change = approve(
        services.create(actor=lead, **proposal(admin, training_topics=["Dispatch"])), admin
    )
    plan = selectors.current_plan(change)
    with pytest.raises(DatabaseError), transaction.atomic():
        plan.training.update(evidence=completed)
    services.close(**closure(change, lead, training={plan.training.get().pk: completed.pk}))
    with pytest.raises(DatabaseError), transaction.atomic():
        plan.training.update(evidence=None)
    with pytest.raises(DatabaseError), transaction.atomic():
        ChangeRecord.objects.filter(pk=change.pk).update(revision=4, completion_note="Other.")
    check_revision()
    reverse = import_module("documents.migrations.0009_change_control").REVERSE
    with (
        pytest.raises(DatabaseError, match="Cannot reverse"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(reverse)
    assert plan.training.get().evidence_id == completed.pk
