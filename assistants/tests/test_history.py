"""An approval is fixed at consent. Later changes do not rewrite disclosure history."""

from datetime import timedelta
from importlib import import_module

import pytest
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from assistants import base
from assistants.models import ActionReceipt, Activity, Connection, Credential, DeskAction
from assistants.tests.test_policy import account, connect, update
from assistants.tests.test_ticket_tools import desk as desk
from core.models import AccessKind, AccessRecord
from core.security_settings import in_force
from desk.models import EntryKind

pytestmark = pytest.mark.django_db


def _switch():
    rows = {row.key: row for group in in_force() for row in group.facts}
    return rows["assistant-access"]


def test_settings_name_the_person_who_switched_access_not_the_last_editor(settings):
    settings.PUBLIC_URL = "https://example.invalid"
    owner = account("first-manager", "admin")
    other = account("other-manager", "admin")
    assert _switch().value == "Off"
    update(owner, is_enabled=True, roles=["technical"])
    update(other, idle_days=6)
    fact = _switch()
    assert fact.value == "On" and str(owner) in fact.note
    assert str(other) not in fact.note
    update(other, is_enabled=False)
    fact = _switch()
    assert fact.value == "Off" and str(other) in fact.note


def _refused(operation):
    with pytest.raises(DatabaseError), transaction.atomic():
        operation()


def test_grants_and_disclosure_history_never_expand_or_change_retroactively():
    user = account("reader", "technical")
    approval = connect(user, tools=["whoami"], classes=["facts"])
    approvals = Connection.objects.filter(pk=approval.pk)
    item = base.record(Activity.Action.APPROVAL, connection=approval, classes=["facts"])
    history = Activity.objects.filter(pk=item.pk)
    _refused(lambda: approvals.update(tools=["whoami", "get_ticket"]))
    _refused(lambda: approvals.update(classes=["facts", "text"]))
    _refused(lambda: approvals.update(expires_at=timezone.now() + timedelta(days=120)))
    _refused(lambda: history.update(classes=[]))
    _refused(history.delete)
    assert base.end(approval, actor=user, reason="Finished reviewing the trial.")
    _refused(lambda: approvals.update(ended_at=None, end_reason="", ended_by=None))
    assert approvals.get().ended_at
    assert history.get().classes == ["facts"]


def test_a_used_exchange_cannot_be_reset_or_reassigned():
    owner = account("exchange", "technical")
    row = connect(owner)
    code = Credential.objects.create(
        connection=row,
        digest="0" * 64,
        kind=Credential.Kind.CODE,
        challenge="a" * 43,
        expires_at=timezone.now() + timedelta(minutes=1),
    )
    records = Credential.objects.filter(pk=code.pk)
    assert records.update(used_at=timezone.now()) == 1
    _refused(lambda: records.update(used_at=None))
    _refused(lambda: records.update(connection=connect(owner)))


def test_assistant_read_cannot_carry_emergency_authority():
    owner = account("scope", "technical")
    approval = connect(owner)
    _refused(
        lambda: AccessRecord.objects.create(
            account=owner,
            capacity=AccessRecord.Capacity.LABORATORY,
            kind=AccessKind.TICKET,
            assistant_connection_id=approval.pk,
            ticket_id=1,
            emergency_use_id=1,
        )
    )


def test_reversal_protects_action_settings_and_even_ended_approvals():
    reverse = import_module("assistants.migrations.0003_desk_actions").REVERSE
    owner = account("manager", "admin")
    update(owner, is_enabled=True, roles=["admin"], groups=["tickets"])
    connect(owner, tools=["get_ticket"])
    with connection.cursor() as cursor:
        with transaction.atomic():
            cursor.execute(reverse)
            transaction.set_rollback(True)
        update(owner, actions=[DeskAction.TAKE])
        with pytest.raises(DatabaseError, match="Cannot remove assistant"), transaction.atomic():
            cursor.execute(reverse)
        approval = connect(owner, tools=[DeskAction.TAKE])
        update(owner, actions=[])
        assert Connection.objects.get(pk=approval.pk).ended_at
        with pytest.raises(DatabaseError, match="Cannot remove assistant"), transaction.atomic():
            cursor.execute(reverse)


@pytest.mark.parametrize("action", [DeskAction.LOG, DeskAction.RAISE])
def test_intake_reversal_preserves_existing_actions_and_protects_intake_grants(action):
    reverse = import_module("assistants.migrations.0004_intake_actions").REVERSE
    owner = account("manager", "admin")
    update(owner, is_enabled=True, roles=["admin"], groups=["tickets"], actions=[DeskAction.TAKE])
    connect(owner, tools=[DeskAction.TAKE])
    with connection.cursor() as cursor:
        with transaction.atomic():
            cursor.execute(reverse)
        update(owner, actions=[DeskAction.TAKE, action])
        with pytest.raises(DatabaseError, match="ticket intake"), transaction.atomic():
            cursor.execute(reverse)
        approval = connect(owner, tools=[action])
        update(owner, actions=[DeskAction.TAKE])
        assert Connection.objects.get(pk=approval.pk).ended_at
        with pytest.raises(DatabaseError, match="ticket intake"), transaction.atomic():
            cursor.execute(reverse)


def test_intake_reversal_checks_receipts_independently_of_policy_and_grants(desk):
    reverse = import_module("assistants.migrations.0004_intake_actions").REVERSE
    ticket = desk.ticket(1)
    approval = connect(desk.staff, tools=[DeskAction.NOTE])

    def receipt(action, digit):
        entry = ticket.entries.create(author=desk.staff, kind=EntryKind.NOTE, body="Intake note")
        ActionReceipt.objects.create(
            connection=approval,
            operation=action,
            key_digest=digit * 64,
            request_digest=digit * 64,
            ticket=ticket,
            revision=ticket.revision,
            entry=entry,
        )

    with connection.cursor() as cursor:
        receipt(DeskAction.NOTE, "1")
        cursor.execute(reverse)
        receipt(DeskAction.LOG, "2")
        with pytest.raises(DatabaseError, match="ticket intake"), transaction.atomic():
            cursor.execute(reverse)
