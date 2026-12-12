"""Permanent schedule and named hold decisions on synthetic records."""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Barrier
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.http import Http404

from accounts.models import User
from core.models import AuditEvent
from desk.models import ServiceRequest
from desk.tests.conftest import category as category
from desk.tests.conftest import group as group
from desk.tests.conftest import make_user as make_user
from desk.tests.test_contract import new_request
from jobs.models import JobSettings
from region_access.models import RegionGrant, RegionPolicy
from retention import services
from retention.models import MAX_PERIODS, HoldChange, ReviewPeriod

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(make_user):
    return make_user("retention_editor", "admin")


@pytest.fixture
def ticket(admin, category):
    return new_request(admin, category)


def period(actor, **values):
    defaults = dict(
        category="tickets", amount=1, unit="years", reason="  Local policy  ", expected_revision=0
    )
    return services.change_period(actor=actor, **(defaults | values))


def hold(actor, ticket, **values):
    defaults = dict(
        source="tickets",
        record_id=str(ticket.pk),
        held=True,
        reason="Review open",
        expected_revision=0,
    )
    return services.change_hold(actor=actor, **(defaults | values))


def test_every_change_requires_a_current_human_admin(admin, ticket, make_user):
    automated = make_user("automatic", "admin")
    JobSettings.objects.update_or_create(pk=1, defaults={"system_account": automated})
    User.objects.filter(pk=admin.pk).update(is_active=False)
    for actor in (None, automated, admin, make_user("lead", "supervisor")):
        assert not services.can_manage_periods(actor)
        with pytest.raises(PermissionDenied):
            services.require_admin(actor)
        with pytest.raises(PermissionDenied):
            period(actor)
        with pytest.raises(PermissionDenied):
            hold(actor, ticket)
    assert not AuditEvent.objects.filter(action__startswith="retention.").exists()


def test_region_access_rechecked_when_releasing_and_when_setting_period(admin, ticket):
    placed = hold(admin, ticket)
    RegionPolicy.objects.create(is_enabled=True)
    assert services.require_admin(admin) == admin
    assert not services.can_manage_periods(admin)
    with pytest.raises(PermissionDenied):
        period(admin)
    with pytest.raises(Http404):
        hold(admin, ticket, expected_revision=1, held=False)
    assert HoldChange.objects.get() == placed
    RegionGrant.objects.create(user=admin, granted_by=admin, region=None)
    period(admin)
    hold(admin, ticket, expected_revision=1, held=False, reason="Finished")


def test_period_changes_and_clearing_preserve_earlier_decisions(admin, make_user):
    other = make_user("other_editor", "admin")
    assert services.period_for("tickets") is None
    first = period(admin)
    assert str(first) == "1 year" and first.actor == admin and first.reason == "Local policy"
    with pytest.raises(ValidationError, match="changed"):
        period(admin, amount=2)
    with pytest.raises(ValidationError, match="Change"):
        period(admin, expected_revision=1)
    second = period(other, amount=6, unit="months", expected_revision=1)
    assert str(second) == "6 months"
    cleared = period(other, amount=None, unit="", expected_revision=2, reason="Review policy")
    assert services.period_for("tickets") == cleared and str(cleared) == "Not set"
    assert list(services.period_history("tickets")) == [cleared, second, first]
    assert services.period_for("files") is None
    assert list(
        AuditEvent.objects.filter(action="retention.period_changed").values_list("actor", "reason")
    ) == [(user.pk, "Review period changed.") for user in (admin, other, other)]


def test_invalid_or_missing_periods(admin):
    for values in (
        {"category": "other"},
        {"amount": False},
        {"amount": 0},
        {"amount": 1.1},
        {"amount": None},
        {"amount": None, "unit": ""},
        {"unit": "weeks"},
        {"unit": ""},
        {"reason": "  "},
        {"reason": "x" * 2001},
        {"expected_revision": False},
    ):
        with pytest.raises(ValidationError):
            period(admin, **values)
    for unit, maximum in MAX_PERIODS.items():
        with pytest.raises(ValidationError):
            period(admin, unit=unit, amount=maximum + 1)
    assert not ReviewPeriod.objects.exists()


def test_hold_on_one_open_record_without_schedule_can_be_released_and_placed_again(
    admin, ticket, category, make_user
):
    other = make_user("reviewer", "admin")
    new_request(admin, category)
    held = ServiceRequest.objects.filter(services.held_condition("tickets"))
    assert not held.exists()
    for values in ({"held": False}, {"held": 1}, {"reason": "  "}):
        with pytest.raises(ValidationError):
            hold(admin, ticket, **values)
    placed = hold(admin, ticket)
    assert held.get() == ticket
    assert not ServiceRequest.objects.filter(services.held_condition("ticket-files")).exists()
    with pytest.raises(ValidationError, match="already"):
        hold(admin, ticket, expected_revision=1)
    with pytest.raises(ValidationError, match="changed"):
        hold(admin, ticket, held=False)
    released = hold(other, ticket, expected_revision=1, held=False, reason="  Review complete ")
    assert not held.exists() and released.reason == "Review complete"
    assert released.actor == other and not released.held
    again = hold(admin, ticket, expected_revision=2)
    assert services.hold_for("tickets", str(ticket.pk)) == again
    assert list(services.hold_history("tickets", str(ticket.pk))) == [again, released, placed]
    events = AuditEvent.objects.filter(object_type="retention.holdchange")
    assert list(events.values_list("action", "reason")) == [
        ("retention.hold_placed", "Hold placed."),
        ("retention.hold_released", "Hold released."),
        ("retention.hold_placed", "Hold placed."),
    ]
    assert all(event.before == event.after == {} for event in events)
    assert ServiceRequest.objects.get(pk=ticket.pk).revision == ticket.revision


def test_failed_audit_rolls_back_the_decision(admin, ticket):
    with patch.object(services, "record_event", side_effect=RuntimeError("audit failed")):
        with pytest.raises(RuntimeError, match="audit failed"):
            period(admin)
        with pytest.raises(RuntimeError, match="audit failed"):
            hold(admin, ticket)
    assert not HoldChange.objects.exists() and not ReviewPeriod.objects.exists()


@pytest.mark.parametrize("model", [ReviewPeriod, HoldChange])
def test_database_preserves_history_after_first_use(admin, ticket, model):
    if model is ReviewPeriod:
        period(admin)
    else:
        hold(admin, ticket)
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        model.objects.update(reason="Replace reason")
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        model.objects.all().delete()
    reverse = import_module("retention.migrations.0001_initial").REVERSE
    with pytest.raises(DatabaseError, match="Cannot reverse retention"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(reverse)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("model", [ReviewPeriod, HoldChange])
def test_concurrent_first_decisions_accept_only_one(admin, ticket, model, monkeypatch):
    barrier = Barrier(2)

    if model is ReviewPeriod:
        # Force both editors to see revision zero before either attempts the insert.
        read = services.period_for

        def simultaneous_read(category):
            current = read(category)
            barrier.wait(timeout=10)
            return current

        monkeypatch.setattr(services, "period_for", simultaneous_read)

    def save():
        try:
            if model is ReviewPeriod:
                return period(admin)
            # Holds serialize at the target lock, before reading the hold state.
            barrier.wait(timeout=10)
            return hold(admin, ticket)
        except ValidationError as error:
            assert "changed" in str(error)
            return None
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as workers:
        pending = [workers.submit(save) for _ in range(2)]
        results = [task.result(timeout=30) for task in pending]
    assert None in results and model.objects.get() in results
    assert AuditEvent.objects.filter(action__startswith="retention.").count() == 1
