"""Staff vocabulary, ticket corrections and competing changes, all on synthetic tickets."""

from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction

from core.models import AuditEvent
from desk import services as desk
from desk import timeline
from desk.models import ServiceRequest, Status
from desk.problem_reasons import services
from desk.problem_reasons.models import ProblemReason
from desk.visibility import client_visible
from jobs.models import Notice
from region_access.models import RegionGrant, RegionPolicy
from taxonomy.models import RequestCategory
from teams.models import TeamPolicy

from .test_contract import new_request, set_status
from .test_review_assignment_lock_order_verify3 import Held, Session

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(make_user):
    return make_user("reason_admin", "admin")


@pytest.fixture
def requisition(group):
    return RequestCategory.objects.create(
        key="requisition-information", name="Information request", parent=group
    )


@pytest.fixture
def item(admin, sample_category):
    return services.create(actor=admin, category=sample_category, name="  Routing   question ")


@pytest.fixture
def ticket(agent, sample_category):
    return new_request(agent, sample_category)


def rename(actor, item, reason="Clarify name"):
    return services.update(
        actor=actor,
        problem_reason_id=item.pk,
        expected_revision=item.revision,
        name="Routing review",
        reason=reason,
    )


def retire(actor, item):
    return services.retire(
        actor=actor, problem_reason_id=item.pk, expected_revision=item.revision, reason="Obsolete"
    )


def assign(actor, ticket, item, reason="", **extra):
    return services.set_problem_reason(
        actor=actor,
        ticket_id=ticket.pk,
        expected_revision=ticket.revision,
        problem_reason=item,
        reason=reason,
        **extra,
    )


def move(actor, ticket, category, reason="", **extra):
    return desk.update_properties(
        actor=actor,
        request=ticket,
        expected_revision=ticket.revision,
        priority=ticket.priority,
        category=category,
        reason=reason,
        **extra,
    )


def changes(ticket):
    return AuditEvent.objects.filter(
        action="request.problem_reason_changed", object_id=str(ticket.pk)
    )


def test_unrestricted_admin_only(admin, agent, clinic_portal, item):
    RegionPolicy.objects.create(is_enabled=True)
    for actor in (agent, clinic_portal, admin, None):
        with pytest.raises(PermissionDenied):
            services.create(actor=actor, category=item.category, name="Other")
        with pytest.raises(PermissionDenied):
            rename(actor, item)
        with pytest.raises(PermissionDenied):
            retire(actor, item)
    RegionGrant.objects.create(user=admin, granted_by=admin)
    renamed = rename(admin, item)
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        retire(admin, renamed)


def test_setup_checks_current_category_group_and_normalized_names(
    admin, item, category, group, requisition
):
    assert item.name == "Routing question"
    for invalid in (group, category, None):
        with pytest.raises(ValidationError, match="category"):
            services.create(actor=admin, category=invalid, name="Other")
    for name in ("", "x" * 81, "routing QUESTION", "Ｒouting question"):
        with pytest.raises(ValidationError, match="name"):
            services.create(actor=admin, category=item.category, name=name)
    assert services.create(actor=admin, category=requisition, name=item.name).pk != item.pk
    for target in (item.category, group):
        rows = RequestCategory.objects.filter(pk=target.pk)
        rows.update(is_active=False)
        with pytest.raises(ValidationError, match="category"):
            services.create(actor=admin, category=item.category, name="Other")
        rows.update(is_active=True)


def test_definition_history_and_permanent_retirement(admin, item, requisition):
    with pytest.raises(ValidationError, match="reason"):
        rename(admin, item, reason=" ")
    with (
        patch.object(services, "record_event", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        retire(admin, item)
    renamed = rename(admin, item)
    with pytest.raises(ValidationError, match="changed"):
        retire(admin, item)
    row = ProblemReason.objects.filter(pk=item.pk)
    with pytest.raises(DatabaseError), transaction.atomic():
        row.update(category=requisition, revision=3)
    ended = retire(admin, renamed)
    assert ended.revision == 3 and ended.updated_by == admin and ended.retired_at
    with pytest.raises(ValidationError, match="retired"):
        rename(admin, ended)
    with pytest.raises(ValidationError, match="already"):
        services.create(actor=admin, category=item.category, name=renamed.name)
    with pytest.raises(DatabaseError), transaction.atomic():
        row.update(retired_at=None, revision=4)
    with pytest.raises(DatabaseError), transaction.atomic():
        row.delete()
    created, edited, retired = AuditEvent.objects.filter(object_type="desk.problemreason")
    assert created.actor == admin and created.after["category"] == item.category_id
    assert edited.before["name"] == item.name and edited.reason == "Clarify name"
    assert retired.after["name"] == renamed.name and retired.reason == "Obsolete"


def test_corrections_preserve_names_in_audit_and_only_ids_in_timeline(admin, agent, item, ticket):
    other = services.create(actor=admin, category=item.category, name="Follow up")
    count = Notice.objects.count()
    first = assign(agent, ticket, item)
    assert first.revision == ticket.revision + 1
    with pytest.raises(ValidationError, match="ticket changed"):
        assign(agent, ticket, other)
    with pytest.raises(ValidationError, match="Change the problem reason"):
        assign(agent, first, item)
    for selection in (other, None):
        with pytest.raises(ValidationError, match="required"):
            assign(agent, first, selection, reason=" ")
    second = assign(agent, first, other, reason="Correct selection")
    cleared = assign(admin, second, None, reason="Duplicate ticket")
    assert cleared.problem_reason_id is None
    rename(admin, item)
    added, corrected, removed = timeline.audit_changes(changes(ticket), request=None)
    assert added.actor == agent and added.after["problem_reason_id"] == item.pk
    assert corrected.changes == [("Problem reason", item.name, other.name)]
    assert corrected.reason == "Correct selection"
    assert removed.actor == admin and removed.reason == "Duplicate ticket"
    entries = ticket.entries.filter(event_action="problem_reason_changed")
    assert not client_visible(entries).exists()
    assert Notice.objects.count() == count
    first_entry, correction, last_entry = timeline.describe(list(entries))
    assert first_entry.author == agent and last_entry.phrase == "Problem reason cleared"
    assert correction.event_data == {
        "old_problem_reason_id": item.pk,
        "problem_reason_id": other.pk,
    }


def test_ineligible_wrong_category_stale_and_retired_choices(
    admin, agent, ticket, item, category, requisition
):
    other = services.create(actor=admin, category=requisition, name=item.name)
    with pytest.raises(ValidationError, match="category"):
        assign(agent, new_request(agent, category), item)
    for invalid in (
        other,
        "unknown",
        ProblemReason(pk=9999999),
        ProblemReason(pk=item.pk, revision=True),
    ):
        with pytest.raises(ValidationError, match="changed"):
            assign(agent, ticket, invalid)
    renamed = rename(admin, item)
    with pytest.raises(ValidationError, match="changed"):
        assign(agent, ticket, item)
    attached = assign(agent, ticket, renamed)
    ended = retire(admin, renamed)
    attached.refresh_from_db()
    assert attached.problem_reason == ended
    earlier = services.applied_version(renamed)
    with pytest.raises(ValidationError, match="changed"):
        assign(agent, attached, None, "Replace", original_problem_reason=earlier)
    cleared = assign(
        agent, attached, None, "Correct", original_problem_reason=services.applied_version(ended)
    )
    with pytest.raises(ValidationError, match="changed"):
        assign(agent, cleared, ended)
    with pytest.raises(DatabaseError), transaction.atomic():
        ServiceRequest.objects.filter(pk=ticket.pk).update(problem_reason=ended)


def test_priority_keeps_retired_reason_and_move_clears_it_once(
    admin, agent, ticket, item, requisition
):
    assigned = assign(agent, ticket, item)
    ended = retire(admin, item)
    raised = desk.update_properties(
        actor=agent,
        request=assigned,
        expected_revision=assigned.revision,
        priority="urgent",
        category=assigned.category,
    )
    assert raised.problem_reason == ended and changes(ticket).count() == 1
    with pytest.raises(DatabaseError), transaction.atomic():
        ServiceRequest.objects.filter(pk=ticket.pk).update(category=requisition)
    with pytest.raises(ValidationError, match="reason"):
        move(agent, raised, requisition)
    with pytest.raises(ValidationError, match="changed"):
        move(
            agent,
            raised,
            requisition,
            "Fix",
            original_problem_reason=services.applied_version(item),
        )
    moved = move(
        agent,
        raised,
        requisition,
        "Fix category",
        original_problem_reason=services.applied_version(ended),
    )
    assert moved.category == requisition and moved.problem_reason_id is None
    assert moved.revision == raised.revision + 1
    added, cleared = changes(ticket)
    assert cleared.before == added.after and cleared.reason == "Fix category"
    assert cleared.after["problem_reason_id"] is None


def test_failed_audits_roll_back_reason_and_category(admin, ticket, item, category):
    with (
        patch.object(services, "record_event", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        assign(admin, ticket, item)
    assert not ticket.entries.filter(event_action="problem_reason_changed").exists()
    assigned = assign(admin, ticket, item)
    revision = assigned.revision
    with patch.object(desk, "record_event", side_effect=RuntimeError), pytest.raises(RuntimeError):
        move(admin, assigned, category, "Fix category")
    assigned.refresh_from_db()
    assert assigned.revision == revision and assigned.problem_reason == item
    assert assigned.category_id == ticket.category_id and changes(ticket).count() == 1
    assert ticket.entries.filter(event_action="problem_reason_changed").count() == 1


def test_ordinary_access_rechecked_and_closed_tickets_read_only(
    admin, agent, clinic_portal, ticket, item, join
):
    with pytest.raises(PermissionDenied):
        assign(clinic_portal, ticket, item)
    RegionPolicy.objects.create(is_enabled=True)
    with pytest.raises(ServiceRequest.DoesNotExist):
        assign(admin, ticket, item)
    RegionGrant.objects.create(user=admin, granted_by=admin)
    RegionGrant.objects.create(user=agent, granted_by=admin)
    TeamPolicy.objects.create(is_enabled=True)
    with pytest.raises(ServiceRequest.DoesNotExist):
        assign(agent, ticket, item)
    join(agent, ticket.team)
    assigned = assign(agent, ticket, item)
    agent.groups.clear()
    with pytest.raises(PermissionDenied):
        assign(agent, assigned, None, "Remove")
    set_status(assigned, Status.CLOSED)
    with pytest.raises(ValidationError, match="closed"):
        assign(admin, assigned, None, "Remove")
    assert changes(ticket).count() == 1


@pytest.mark.django_db(transaction=True)
def test_assignment_waits_for_retirement(admin, agent, ticket, item):
    held = Held(lambda: retire(admin, item))
    try:
        pending = Session(lambda: assign(agent, ticket, item)).start()
        assert pending.waiting_or_ended() == "waiting"
    finally:
        assert held.release() == "done"
    assert pending.join() == "refused" and "problem_reason" in pending.error.message_dict
    assert not changes(ticket).exists()


@pytest.mark.django_db(transaction=True)
def test_assignment_loses_access_while_waiting_for_category(agent, ticket, item):
    held = Held(
        lambda: RequestCategory.objects.filter(pk=ticket.category_id).update(is_restricted=True)
    )
    try:
        pending = Session(lambda: assign(agent, ticket, item)).start()
        assert pending.waiting_or_ended() == "waiting"
    finally:
        assert held.release() == "done"
    assert pending.join() == "not found"
    assert not changes(ticket).exists()


@pytest.mark.django_db(transaction=True)
def test_move_waits_for_assignment_and_rejects_stale_revision(admin, agent, ticket, item, category):
    held = Held(lambda: assign(agent, ticket, item))
    try:
        pending = Session(lambda: move(admin, ticket, category, "Fix")).start()
        assert pending.waiting_or_ended() == "waiting"
    finally:
        assert held.release() == "done"
    assert pending.join() == "refused" and "ticket changed" in str(pending.error)
    ticket.refresh_from_db()
    assert ticket.problem_reason == item
