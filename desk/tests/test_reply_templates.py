"""Setup history and the read-only, ticket-scoped choice of message text."""

from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone

from accounts.models import User
from core.models import AuditEvent
from desk.models import EntryKind, ReplyTemplate, ServiceRequest, Status
from desk.reply_templates import selectors, services
from desk.reply_templates.models import validate_text
from locations.models import PerformingLaboratory
from region_access.models import RegionGrant, RegionPolicy
from teams.models import Team, TeamPolicy

from .test_contract import new_request, set_status
from .test_review_assignment_lock_order_verify3 import Held, Session

pytestmark = pytest.mark.django_db
REPLY = dict(name="Acknowledgement", kind=EntryKind.REPLY, text="Thank you for your message.")


@pytest.fixture
def admin(make_user):
    return make_user("template_admin", "admin")


@pytest.fixture
def ticket(agent, category):
    return new_request(agent, category)


def create(admin, **fields):
    return services.create(actor=admin, **(REPLY | fields))


def change(actor, template, **fields):
    return services.update(
        actor=actor,
        template_id=template.pk,
        expected_revision=template.revision,
        **(REPLY | {"reason": "Use the revised wording."} | fields),
    )


def retire(actor, template, reason="No longer used."):
    return services.retire(
        actor=actor, template_id=template.pk, expected_revision=template.revision, reason=reason
    )


def choices(actor, ticket, kind=EntryKind.REPLY, template_id=None):
    return selectors.for_ticket(
        actor=actor,
        ticket_id=ticket.pk,
        kind=kind,
        expected_revision=ticket.revision,
        template_id=template_id,
    )


def test_setup_rechecks_human_admin_and_all_regions(admin, agent, clinic_portal, make_user):
    template = create(admin)
    RegionPolicy.objects.create(is_enabled=True)
    for actor in (admin, agent, clinic_portal, make_user("lead", "supervisor"), None):
        assert not selectors.can_manage(actor)
        with pytest.raises(PermissionDenied):
            selectors.managed_templates(actor)
        with pytest.raises(PermissionDenied):
            selectors.history(actor, template.pk)
        with pytest.raises(PermissionDenied):
            create(actor)
        with pytest.raises(PermissionDenied):
            change(actor, template)
        with pytest.raises(PermissionDenied):
            retire(actor, template)
    RegionGrant.objects.create(user=admin, granted_by=admin, region=None)
    assert selectors.managed_templates(admin).get() == template
    User.objects.filter(pk=admin.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        retire(admin, template)


def test_history_is_attributed_and_retirement_is_permanent(admin, make_user, quality):
    other = make_user("editor", "admin")
    first = create(admin)
    for reason in ("", "  "):
        with pytest.raises(ValidationError, match="why"):
            change(admin, first, name="Confirmation", reason=reason)
        with pytest.raises(ValidationError, match="why"):
            retire(admin, first, reason)
    with pytest.raises(ValidationError, match="Change at least"):
        change(admin, first)
    edited = change(other, first, team=quality, text="  Confirmed.  ")
    with pytest.raises(ValidationError, match="changed"):
        change(admin, first, name="Confirmation")
    with pytest.raises(ValidationError, match="changed"):
        retire(admin, first)
    retired = retire(admin, edited)
    with pytest.raises(ValidationError, match="retired"):
        change(other, retired)
    with pytest.raises(ValidationError, match="retired"):
        retire(other, retired)
    assert retired.retired_at and retired.updated_by == admin and retired.revision == 3
    end, edit, start = selectors.history(admin, first.pk)
    assert [event.action for event in (start, edit, end)] == [
        "desk.reply_template_created",
        "desk.reply_template_changed",
        "desk.reply_template_retired",
    ]
    assert start.actor == end.actor == admin and edit.actor == other
    assert start.before == {} and start.after == edit.before and edit.after == end.before
    assert edit.after["team_name"] == quality.name and edit.after["text"] == "Confirmed."
    assert edit.reason == "Use the revised wording." and end.reason == "No longer used."
    assert end.after["retired_at"] and end.after["revision"] == 3
    assert selectors.managed_templates(other).get() == retired


def test_audit_failure_rolls_back_and_database_protects_retirement(admin):
    template = create(admin)
    with (
        patch.object(services, "record_event", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        retire(admin, template)
    template.refresh_from_db()
    assert not template.retired_at and template.revision == 1
    row = ReplyTemplate.objects.filter(pk=template.pk)
    with pytest.raises(DatabaseError), transaction.atomic():
        row.update(retired_at=timezone.now(), revision=2, text="Replaced")
    retire(admin, template)
    with pytest.raises(DatabaseError), transaction.atomic():
        row.update(retired_at=None, revision=3)
    with pytest.raises(DatabaseError), transaction.atomic():
        row.delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        selectors.history(admin, template.pk).update(reason="Replaced")


def test_active_names_are_distinct_within_kind_and_team(admin, quality):
    first = create(admin)
    with pytest.raises(ValidationError, match="already"):
        create(admin, name=first.name.upper())
    create(admin, kind=EntryKind.NOTE)
    scoped = create(admin, team=quality)
    with pytest.raises(ValidationError, match="already"):
        create(admin, name=first.name.lower(), team=quality)
    Team.objects.filter(pk=quality.pk).update(is_active=False)
    with pytest.raises(ValidationError, match="active team"):
        create(admin, team=quality, name="Another")
    with pytest.raises(ValidationError, match="active team"):
        change(admin, scoped, team=quality, name="Another")
    retire(admin, scoped)
    retire(admin, first)
    assert create(admin).pk != first.pk


def test_validation_precedes_storage(admin):
    for fields in (
        {"kind": EntryKind.CONTACT},
        {"text": "{other}"},
        {"text": " "},
        {"text": "x" * 5001},
        {"name": " "},
        {"name": "x" * 121},
    ):
        with pytest.raises(ValidationError):
            create(admin, **fields)
    assert not ReplyTemplate.objects.exists()


@pytest.mark.parametrize(
    "text",
    [
        "{{ticket_number}}",
        "}",
        "{",
        "{}",
        "{ ticket_number }",
        "{client_name!s}",
        "{ticket_number:12}",
        "{client_name.attribute}",
        "{laboratory_name[1]}",
        "{other}",
    ],
)
def test_only_exact_placeholders(text):
    with pytest.raises(ValidationError, match="braces"):
        validate_text(text)


def test_one_pass_uses_ticket_values_and_writes_nothing(
    admin, agent, clinic, category, django_assert_num_queries
):
    clinic.name = r"Example {laboratory_name} & <North> \1"
    clinic.save()
    ticket = new_request(agent, category, client=clinic)
    lab = PerformingLaboratory.objects.create(name="Example West", code="WEST")
    ServiceRequest.objects.filter(pk=ticket.pk).update(laboratory=lab)
    template = create(
        admin, text="{ticket_number} {client_name}\n{laboratory_name} {ticket_number}"
    )
    create(admin, name="Other")
    before = AuditEvent.objects.count(), ticket.entries.count()
    with django_assert_num_queries(4):
        rendered = choices(agent, ticket)
    assert rendered[0] == {
        "id": template.pk,
        "revision": 1,
        "name": template.name,
        "kind": "reply",
        "team": "",
        "text": f"{ticket.number} {clinic.name}\n{lab.name} {ticket.number}",
    }
    assert (AuditEvent.objects.count(), ticket.entries.count()) == before
    assert ServiceRequest.objects.get(pk=ticket.pk).revision == ticket.revision


def test_membership_applies_to_every_role_and_is_rechecked(
    agent, admin, ticket, quality, join, make_user
):
    all_staff = create(admin)
    scoped = create(admin, team=quality)
    note = create(admin, kind=EntryKind.NOTE, team=quality)
    create(admin, name="Client greeting", text="Hello {client_name}")
    assert ticket.client is None and ticket.team != quality
    for actor in (agent, admin, make_user("lead", "supervisor")):
        assert [row["id"] for row in choices(actor, ticket)] == [all_staff.pk]
        member = join(actor, quality)
        assert [row["id"] for row in choices(actor, ticket)] == [all_staff.pk, scoped.pk]
        assert choices(actor, ticket, template_id=note.pk) == []
        assert choices(actor, ticket, EntryKind.NOTE)[0]["id"] == note.pk
        member.delete()
        assert choices(actor, ticket, template_id=scoped.pk) == []
    join(agent, quality)
    Team.objects.filter(pk=quality.pk).update(is_active=False)
    assert choices(agent, ticket, EntryKind.NOTE) == []
    retire(admin, all_staff)
    assert choices(agent, ticket) == []


def test_ordinary_access_and_current_ticket_state_are_required(
    agent, admin, ticket, clinic_portal, privacy_category, join
):
    create(admin)
    with pytest.raises(PermissionDenied):
        choices(clinic_portal, ticket)
    with pytest.raises(ValidationError):
        choices(agent, ticket, EntryKind.CONTACT)
    restricted = new_request(admin, privacy_category)
    with pytest.raises(ServiceRequest.DoesNotExist):
        choices(agent, restricted)
    TeamPolicy.objects.create(is_enabled=True)
    with pytest.raises(ServiceRequest.DoesNotExist):
        choices(agent, ticket)
    join(agent, ticket.team)
    assert choices(agent, ticket)
    RegionPolicy.objects.create(is_enabled=True)
    with pytest.raises(ServiceRequest.DoesNotExist):
        choices(admin, ticket)
    ServiceRequest.objects.filter(pk=ticket.pk).update(revision=2)
    with pytest.raises(ValidationError, match="changed"):
        choices(agent, ticket)
    set_status(ticket, Status.CLOSED)
    with pytest.raises(ValidationError, match="closed"):
        choices(agent, ticket)
    assert choices(agent, ticket, EntryKind.NOTE) == []
    User.objects.filter(pk=agent.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        choices(agent, ticket, EntryKind.NOTE)


@pytest.mark.django_db(transaction=True)
def test_retirement_waits_for_an_edit_and_rechecks_revision(admin):
    first = create(admin)
    held = Held(lambda: change(admin, first, text="New wording"))
    try:
        pending = Session(lambda: retire(admin, first)).start()
        assert pending.waiting_or_ended() == "waiting"
    finally:
        assert held.release() == "done"
    assert pending.join() == "refused" and "changed" in str(pending.error)
    first.refresh_from_db()
    assert first.revision == 2 and not first.retired_at


@pytest.mark.django_db(transaction=True)
def test_second_creator_gets_a_field_error_after_concurrent_insert(admin):
    held = Held(lambda: create(admin))
    try:
        pending = Session(lambda: create(admin, name=REPLY["name"].upper())).start()
        assert pending.waiting_or_ended() == "waiting"
    finally:
        assert held.release() == "done"
    assert pending.join() == "refused" and "name" in pending.error.message_dict
    assert ReplyTemplate.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_new_scope_waits_for_team_deactivation(admin, quality):
    held = Held(lambda: Team.objects.filter(pk=quality.pk).update(is_active=False))
    try:
        pending = Session(lambda: create(admin, team=quality)).start()
        assert pending.waiting_or_ended() == "waiting"
    finally:
        assert held.release() == "done"
    assert pending.join() == "refused" and "team" in pending.error.message_dict
    assert not ReplyTemplate.objects.exists()
