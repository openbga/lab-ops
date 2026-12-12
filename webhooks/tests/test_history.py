"""PostgreSQL protects webhook approvals, event facts and every delivery attempt."""

from importlib import import_module

import pytest
from django.apps import apps
from django.contrib.auth.models import Group
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from accounts.models import User
from desk.models import ServiceRequest
from inbound.services import connect
from links.models import ExternalSystem
from taxonomy.models import RequestCategory
from teams.models import Team
from webhooks.models import Delivery, DeliveryAttempt, Error, Event, State, Subscription

pytestmark = pytest.mark.django_db


@pytest.fixture
def approval():
    admin = User.objects.create_user("manager", "manager@example.invalid")
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    system = ExternalSystem.objects.create(key="partner", name="Partner")
    return Subscription.objects.create(
        connection=connect(actor=admin, system_id=system.pk),
        destination="dispatch",
        url="https://partner.example/updates",
        events=[Event.OPENED],
        changed_by=admin,
    )


@pytest.fixture
def notice(approval):
    ticket = ServiceRequest.objects.create(
        number="REQ-000901",
        category=RequestCategory.objects.create(key="requests", name="Requests"),
        team=Team.objects.create(slug="support", name="Support"),
        created_by=approval.changed_by,
        subject="Synthetic question",
        channel="phone",
    )
    return Delivery.objects.create(
        subscription=approval,
        subscription_revision=approval.revision,
        event=Event.OPENED,
        ticket=ticket,
        number=ticket.number,
        revision=ticket.revision,
    )


def test_cannot_reassign_erase_or_change_approval_in_place(approval):
    rows = Subscription.objects.filter(pk=approval.pk)
    with pytest.raises(DatabaseError), transaction.atomic():
        rows.update(destination="changed", revision=2)
    with pytest.raises(DatabaseError), transaction.atomic():
        rows.update(url="https://partner.example/new")
    with pytest.raises(IntegrityError), transaction.atomic():
        rows.update(events=["unknown"], revision=2)
    with pytest.raises(DatabaseError), transaction.atomic():
        rows.delete()
    migration = import_module("webhooks.migrations.0001_initial")
    with pytest.raises(DatabaseError, match="cannot be reversed"):
        migration.refuse_reverse(apps, connection.schema_editor())


def test_queued_event_facts_and_final_state_are_immutable(notice):
    rows = Delivery.objects.filter(pk=notice.pk)
    with pytest.raises(DatabaseError), transaction.atomic():
        rows.update(subscription_revision=2)
    with pytest.raises(DatabaseError), transaction.atomic():
        rows.update(number="REQ-000002")
    with pytest.raises(DatabaseError), transaction.atomic():
        rows.delete()
    with pytest.raises(IntegrityError), transaction.atomic():
        rows.update(last_error="response body")
    rows.update(state=State.NOT_SENT)
    with pytest.raises(DatabaseError), transaction.atomic():
        rows.update(state=State.WAITING)


def test_one_target_and_one_delivery_per_revision_and_receiver(notice):
    fields = {
        "subscription": notice.subscription,
        "subscription_revision": notice.subscription_revision,
        "event": notice.event,
        "number": notice.number,
        "revision": notice.revision,
        "ticket": notice.ticket,
    }
    for changes in (
        {},
        {"subscription_revision": 2},
        {"revision": 2, "status_code": "open"},
        {"revision": 2, "ticket": None},
        {"event": Event.CAPA, "status_code": "open"},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            Delivery.objects.create(**(fields | changes))
    Delivery.objects.create(**(fields | {"revision": 2}))


def test_attempts_keep_only_fixed_outcomes_and_cannot_be_edited(notice):
    history = notice.history
    with pytest.raises(IntegrityError), transaction.atomic():
        history.create(attempt=1, state=State.WAITING, error="response body")
    history.create(attempt=1, state=State.WAITING, error=Error.UNAVAILABLE)
    with pytest.raises(IntegrityError), transaction.atomic():
        history.create(attempt=1, state=State.SENT)
    with pytest.raises(DatabaseError), transaction.atomic():
        history.update(attempted_at=timezone.now())
    with pytest.raises(DatabaseError), transaction.atomic():
        history.all().delete()
    assert DeliveryAttempt.objects.get().error == Error.UNAVAILABLE
