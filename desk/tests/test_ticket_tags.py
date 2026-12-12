"""Staff classification, its audit history and the queues that match it."""

from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.http import QueryDict
from django.utils import timezone

from core.models import AuditEvent
from desk import lists, saved_views
from desk.models import ServiceRequest, Status
from desk.queues import queue_counts
from desk.tagging import services
from desk.tagging.models import TicketTag, TicketTagAssignment, tags_for_ticket
from region_access.models import RegionGrant, RegionPolicy

from .test_contract import new_request, set_status
from .test_review_assignment_lock_order_verify3 import Held, Session

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(make_user):
    return make_user("tag_admin", "admin")


@pytest.fixture
def tag(admin):
    return services.create(actor=admin, name="  Courier    review  ")


@pytest.fixture
def ticket(agent, category):
    return new_request(agent, category)


def retire(actor, tag):
    return services.retire(
        actor=actor, tag_id=tag.pk, expected_revision=tag.revision, reason="Queue retired."
    )


def assign(actor, ticket, *tags, reason="Check route."):
    return services.set_tags(
        actor=actor,
        ticket_id=ticket.pk,
        expected_revision=ticket.revision,
        tags=tags,
        reason=reason,
    )


def test_only_unrestricted_human_admin_manages_definitions(admin, tag, agent, clinic_portal):
    RegionPolicy.objects.create(is_enabled=True)
    for actor in (agent, clinic_portal, admin, None):
        with pytest.raises(PermissionDenied):
            services.create(actor=actor, name="New tag")
        with pytest.raises(PermissionDenied):
            retire(actor, tag)
    RegionGrant.objects.create(user=admin, granted_by=admin)
    assert retire(admin, tag).retired_at
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        services.create(actor=admin, name="Another tag")


def test_permanent_retirement_reserves_normalized_name_and_preserves_history(admin, tag):
    assert tag.name == "Courier review"
    for value in ("", "x" * 81, "courier REVIEW", "Ｃourier review"):
        with pytest.raises(ValidationError):
            services.create(actor=admin, name=value)
    with pytest.raises(ValidationError, match="reason"):
        services.retire(actor=admin, tag_id=tag.pk, expected_revision=1, reason=" ")
    with (
        patch.object(services, "record_event", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        retire(admin, tag)
    renamed = services.update(
        actor=admin,
        tag_id=tag.pk,
        expected_revision=1,
        name="Route review",
        reason="Use the new name.",
    )
    with pytest.raises(ValidationError, match="changed"):
        retire(admin, tag)
    retired = retire(admin, renamed)
    assert retired.revision == 3 and retired.updated_by == admin
    with pytest.raises(ValidationError, match="already"):
        services.create(actor=admin, name="route REVIEW")
    with pytest.raises(ValidationError, match="retired"):
        retire(admin, retired)
    row = TicketTag.objects.filter(pk=tag.pk)
    with pytest.raises(DatabaseError), transaction.atomic():
        row.update(retired_at=None, revision=4)
    with pytest.raises(DatabaseError), transaction.atomic():
        row.delete()
    created, edited, ended = AuditEvent.objects.filter(object_type="desk.tickettag")
    assert created.actor == admin and edited.reason == "Use the new name."
    assert edited.before["name"] == tag.name and ended.after["name"] == renamed.name
    assert ended.reason == "Queue retired."


def test_tags_hold_their_attribution_and_old_names_in_history(admin, tag, ticket, agent):
    other = services.create(actor=admin, name="Delayed")
    original = assign(agent, ticket, tag, other)
    assert original.revision == ticket.revision + 1
    change = original.entries.get(event_action="tags_changed")
    assert change.author == agent
    assert change.event_data == {"added": [tag.pk, other.pk], "removed": []}
    audit = AuditEvent.objects.get(action="request.tags_changed", object_id=str(ticket.pk))
    assert audit.actor == agent and audit.reason == "Check route."
    assert audit.before == {"tags": []}
    assert audit.after["tags"][0] == {"name": tag.name, "id": tag.pk}
    with pytest.raises(ValidationError, match="ticket changed"):
        assign(agent, ticket)
    renamed = services.update(
        actor=admin,
        tag_id=tag.pk,
        expected_revision=1,
        name="Route review",
        reason="Use the new name.",
    )
    ended = retire(admin, renamed)
    assert list(tags_for_ticket(ticket)) == [other, ended]
    remaining = assign(admin, original, ended)
    assert remaining.tag_assignments.get().added_by == agent
    assert audit.after["tags"][0]["name"] == tag.name
    assert list(tags_for_ticket(remaining)) == [ended]
    cleared = assign(agent, remaining)
    with pytest.raises(ValidationError, match="tag changed"):
        assign(agent, cleared, ended)
    assert not TicketTagAssignment.objects.exists()


def test_unauthorized_closed_stale_and_failed_changes_leave_no_trace(
    admin, tag, ticket, agent, clinic_portal, privacy_category
):
    hidden = new_request(admin, privacy_category)
    with pytest.raises(ServiceRequest.DoesNotExist):
        assign(agent, hidden, tag)
    with pytest.raises(PermissionDenied):
        assign(clinic_portal, ticket, tag)
    with pytest.raises(ValidationError, match="reason"):
        assign(agent, ticket, tag, reason=" ")
    with pytest.raises(ValidationError, match="Add or remove"):
        assign(agent, ticket)
    with (
        patch.object(services, "record_event", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        assign(agent, ticket, tag)
    assert not ticket.entries.filter(event_action="tags_changed").exists()
    assert ServiceRequest.objects.get(pk=ticket.pk).revision == ticket.revision
    agent.groups.clear()
    with pytest.raises(PermissionDenied):
        assign(agent, ticket, tag)
    set_status(ticket, Status.CLOSED)
    with pytest.raises(ValidationError, match="closed"):
        assign(admin, ticket, tag)
    assert not TicketTagAssignment.objects.exists()
    assert not AuditEvent.objects.filter(action="request.tags_changed").exists()


def test_saved_views_share_the_same_scoped_filter_and_counts_after_retirement(
    agent, admin, tag, category, privacy_category, ticket
):
    extra = services.create(actor=admin, name="Call back")
    assign(agent, ticket, tag, extra)
    assign(agent, new_request(agent, category), extra)
    assign(admin, new_request(admin, privacy_category), tag)
    params = QueryDict(f"view=all&tag={tag.pk}")
    saved = saved_views.create_view(
        actor=admin, name="Courier tickets", params=params, shared_with="everyone"
    )
    assert saved.filters == {"view": "all", "tag": str(tag.pk)}
    retire(admin, tag)
    assert list(lists.ordered_requests(agent, params)) == [ticket]
    assert lists.view_queryset(agent, saved.filters).get() == ticket
    for viewer, total, tagged in [(agent, 2, 1), (admin, 3, 2)]:
        counts = queue_counts(
            viewer, [saved.filters, {"view": "all", "tag": "invalid"}], timezone.now()
        )
        assert counts[-3:] == [total, tagged, 0]
    with pytest.raises(ValidationError):
        saved_views.create_view(
            actor=agent, name="Missing", params={"tag": "9999999"}, shared_with="private"
        )


@pytest.mark.django_db(transaction=True)
def test_assignment_waits_for_retirement_and_refuses_old_version(admin, tag, ticket, agent):
    held = Held(lambda: retire(admin, tag))
    try:
        pending = Session(lambda: assign(agent, ticket, tag)).start()
        assert pending.waiting_or_ended() == "waiting"
    finally:
        assert held.release() == "done"
    assert pending.join() == "refused" and "tags" in pending.error.message_dict
    assert not TicketTagAssignment.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_second_editor_waits_for_ticket_and_refuses_stale_choice(admin, tag, ticket, agent):
    extra = services.create(actor=admin, name="Alternate")
    held = Held(lambda: assign(agent, ticket, tag))
    try:
        pending = Session(lambda: assign(admin, ticket, extra)).start()
        assert pending.waiting_or_ended() == "waiting"
    finally:
        assert held.release() == "done"
    assert pending.join() == "refused" and "ticket changed" in str(pending.error)
    assert list(tags_for_ticket(ticket)) == [tag]
