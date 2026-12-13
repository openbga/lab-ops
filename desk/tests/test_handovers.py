"""Flagged notes follow current team access and keep their attributed outcome."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from clients.models import PortalAccess
from core.models import AuditEvent
from desk import services
from desk.models import (
    EntryKind,
    HandoverOutcome,
    ShiftHandover,
    ShiftHandoverEnd,
    Status,
)
from service_levels.models import RequestClock
from teams import services as teams

from .test_contract import new_request, seen
from .test_emergency_restricted import grant, opened
from .test_portal import main
from .test_review_assignment_lock_order_verify3 import Session

pytestmark = pytest.mark.django_db

HANDOVER = "Call the clinic back when dispatch confirms the next pickup."
QUEUE = "Shift handovers"


def flag(actor, ticket, body=HANDOVER):
    return services.add_entry(
        actor=actor,
        request=ticket,
        expected_revision=seen(ticket),
        kind=EntryKind.NOTE,
        body=body,
        handover=True,
    )


def acknowledge(actor, ticket, note, revision=None):
    return services.acknowledge_handover(
        actor=actor,
        request_id=ticket.pk,
        entry_id=note.pk,
        expected_revision=seen(ticket) if revision is None else revision,
    )


def ack_url(ticket, note):
    return reverse("desk:handover-acknowledge", args=[ticket.pk, note.pk])


def detail_url(ticket):
    return reverse("desk:request-detail", args=[ticket.pk])


def export_html(client, ticket):
    response = client.post(
        reverse("desk:request-export", args=[ticket.pk]),
        {"format": "html", "expected_revision": seen(ticket)},
    )
    assert response.status_code == 200
    return b"".join(response.streaming_content).decode()


def events(ticket, phase):
    return AuditEvent.objects.filter(
        object_type="desk.servicerequest",
        object_id=str(ticket.pk),
        action=f"request.handover_{phase}",
    )


def assert_queue(client, reader, *tickets):
    client.force_login(reader)
    response = client.get(reverse("desk:request-list"), {"view": "handovers"})
    assert response.status_code == 200
    assert {row.pk for row in response.context["page_obj"]} == {ticket.pk for ticket in tickets}
    picker = next(item for item in response.context["context_items"] if item["label"] == QUEUE)
    assert picker["count"] == response.context["page_obj"].paginator.count == len(tickets)


@pytest.mark.parametrize("status", [Status.OPEN, Status.WAITING_CLIENT, Status.WAITING_THIRD_PARTY])
def test_note_and_acknowledgement_leave_the_callback_and_clock_alone(
    client, agent, make_user, category, join, status
):
    ticket = new_request(agent, category, channel="email")
    member = make_user("incoming_shift", "technical")
    join(member, ticket.team)
    if status != Status.OPEN:
        services.change_status(
            actor=agent, request=ticket, expected_revision=seen(ticket), status=status
        )
    clock = RequestClock.objects.create(
        request=ticket,
        first_response_due_at=timezone.now() + timedelta(hours=1),
        first_response_minutes=60,
    )
    services.add_entry(
        actor=agent,
        request=ticket,
        kind=EntryKind.CONTACT,
        body="Dispatch delay. The clinic called for an update.",
        contact={
            "direction": "from_client",
            "channel": "phone",
            "with_whom": "Front desk",
            "outcome": "spoke_with",
        },
        expected_revision=seen(ticket),
    )
    before = RequestClock.objects.filter(pk=clock.pk).values().get()
    note = flag(agent, ticket)
    revision = seen(ticket)
    acknowledge(member, ticket, note, revision)
    ticket.refresh_from_db()

    assert ticket.status == status
    assert ticket.revision == revision + 1
    assert RequestClock.objects.filter(pk=clock.pk).values().get() == before
    end = ShiftHandoverEnd.objects.get(handover_id=note.pk)
    assert (end.outcome, end.actor_id) == (HandoverOutcome.ACKNOWLEDGED, member.pk)
    assert note.author_id == agent.pk and note.created_at <= end.created_at
    for phase, who in (("flagged", agent), ("acknowledged", member)):
        event = events(ticket, phase).get()
        assert (event.actor_id, event.after) == (who.pk, {"entry_id": note.pk})
    assert_queue(client, member)
    if status == Status.OPEN:
        waiting = client.get(reverse("desk:request-list"), {"view": "all", "answer": "waiting"})
        assert list(waiting.context["page_obj"]) == [ticket]


def test_queue_counts_tickets_once_and_follows_transfer_and_membership(
    client, agent, make_user, category, join, accessioning
):
    ticket = new_request(agent, category)
    old_member = make_user("old_shift", "technical")
    new_member = make_user("new_shift", "technical")
    supervisor = make_user("desk_supervisor", "supervisor")
    join(old_member, ticket.team)
    membership = join(new_member, accessioning)
    first = flag(agent, ticket)
    second = flag(agent, ticket, "Check the courier's next stop.")
    assert_queue(client, old_member, ticket)
    assert_queue(client, new_member)
    assert_queue(client, supervisor)

    services.assign(
        actor=supervisor, request=ticket, expected_revision=seen(ticket), team=accessioning
    )
    assert_queue(client, old_member)
    detail = main(client.get(detail_url(ticket)))
    assert HANDOVER in detail and escape(second.body) in detail
    assert "Shift handover pending" not in detail
    assert f'id="handover-{first.pk}"' not in detail and "Handover pending" not in detail
    assert "Handover pending" not in export_html(client, ticket)
    assert (
        client.post(ack_url(ticket, first), {"expected_revision": seen(ticket)}).status_code == 403
    )
    client.force_login(supervisor)
    history = main(client.get(reverse("desk:request-history", args=[ticket.pk])))
    assert "Ticket handover flagged" in history
    assert "Handover pending" not in export_html(client, ticket)

    assert_queue(client, new_member, ticket)
    assert "Shift handover pending" in main(client.get(detail_url(ticket)))
    assert "Handover pending" in export_html(client, ticket)
    acknowledge(new_member, ticket, first)
    assert_queue(client, new_member, ticket)
    client.force_login(old_member)
    assert "Handover acknowledged by new_shift" in main(client.get(detail_url(ticket)))
    assert "Handover acknowledged by new_shift" in export_html(client, ticket)
    teams.remove_member(actor=supervisor, membership=membership, reason="Shift cover ended.")
    assert_queue(client, new_member)
    with pytest.raises(PermissionDenied, match="member"):
        acknowledge(new_member, ticket, second)
    assert not ShiftHandoverEnd.objects.filter(handover_id=second.pk).exists()


def test_acknowledgement_is_note_specific_and_post_only(client, agent, make_user, category, join):
    ticket = new_request(agent, category)
    colleague = make_user("team_colleague", "technical")
    join(agent, ticket.team)
    join(colleague, ticket.team)
    note = flag(agent, ticket)
    other = new_request(agent, category, subject="Different ticket")
    other_note = flag(agent, other)
    revision = seen(ticket)
    client.force_login(agent)
    assert client.post(ack_url(ticket, note), {"expected_revision": revision}).status_code == 403
    client.force_login(colleague)
    assert client.get(ack_url(ticket, note)).status_code == 405
    for wrong in (other_note, ticket.entries.order_by("pk").first()):
        assert (
            client.post(ack_url(ticket, wrong), {"expected_revision": revision}).status_code == 404
        )
    stale = client.post(ack_url(ticket, note), {"expected_revision": "bad"}, follow=True)
    assert services.STALE in main(stale)
    response = client.post(ack_url(ticket, note), {"expected_revision": revision}, follow=True)
    assert response.redirect_chain[-1][0].endswith(f"#handover-{note.pk}")
    assert "Handover acknowledged by team_colleague" in main(response)
    assert "Acknowledge handover" not in main(response)
    retry = client.post(ack_url(ticket, note), {"expected_revision": seen(ticket)}, follow=True)
    assert "This handover is no longer pending." in main(retry)
    assert ShiftHandoverEnd.objects.filter(handover_id=note.pk).count() == 1


@pytest.mark.parametrize("kind", [EntryKind.REPLY, EntryKind.CONTACT])
def test_only_notes_can_be_flagged_for_handover(client, agent, category, kind):
    ticket = new_request(agent, category)
    with pytest.raises(ValidationError, match="Flag a shift handover on a note"):
        services.add_entry(
            actor=agent,
            request=ticket,
            expected_revision=ticket.revision,
            kind=kind,
            body=HANDOVER,
            handover=True,
        )
    assert not ticket.entries.filter(body=HANDOVER).exists()
    assert not ShiftHandover.objects.exists()

    client.force_login(agent)
    # Without scripts, a hidden checkbox can still be present after changing entry kind.
    response = client.post(
        reverse("desk:request-entry", args=[ticket.pk]),
        {
            "kind": kind,
            "body": "The clinic was called about the pickup.",
            "handover": "on",
            "contact_direction": "to_client",
            "contact_channel": "phone",
            "contact_outcome": "spoke_with",
            "expected_revision": ticket.revision,
        },
    )
    assert response.status_code == 302
    assert ticket.entries.filter(kind=kind, body="The clinic was called about the pickup.").exists()
    assert not ShiftHandover.objects.exists()


@pytest.mark.parametrize("status", [Status.RESOLVED, Status.CLOSED])
def test_inactive_ticket_keeps_ordinary_notes_but_refuses_a_flag(client, agent, category, status):
    ticket = new_request(agent, category)
    services.change_status(
        actor=agent,
        request=ticket,
        expected_revision=seen(ticket),
        status=Status.RESOLVED,
        summary="The clinic was called.",
    )
    if status == Status.CLOSED:
        services.change_status(
            actor=agent, request=ticket, expected_revision=seen(ticket), status=status
        )
    with pytest.raises(ValidationError, match="open or waiting"):
        flag(agent, ticket)
    client.force_login(agent)
    assert 'name="handover"' not in main(client.get(detail_url(ticket)))
    assert (
        client.post(
            reverse("desk:request-entry", args=[ticket.pk]),
            {
                "kind": EntryKind.NOTE,
                "body": "Telephone number checked.",
                "expected_revision": seen(ticket),
            },
        ).status_code
        == 302
    )
    assert not ShiftHandover.objects.exists()


def test_composer_saves_flag_with_files_and_portal_cannot_read_or_write_it(
    client, agent, category, clinic, clinic_portal, join
):
    ticket = new_request(agent, category, client=clinic)
    join(agent, ticket.team)
    PortalAccess.objects.create(user=clinic_portal, client=clinic, whole_organization=True)
    client.force_login(agent)
    response = client.post(
        reverse("desk:request-entry", args=[ticket.pk]),
        {
            "kind": EntryKind.NOTE,
            "body": HANDOVER,
            "handover": "on",
            "expected_revision": ticket.revision,
            "files": SimpleUploadedFile("dispatch.txt", b"Synthetic dispatch note.", "text/plain"),
        },
        follow=True,
    )
    assert response.status_code == 200
    note = ShiftHandover.objects.get().entry
    assert note.body == HANDOVER and note.attachments.count() == 1
    assert "Handover pending" in main(response)

    client.force_login(clinic_portal)
    response = client.get(reverse("portal:request-detail", args=[ticket.number]))
    assert response.status_code == 200
    assert HANDOVER not in main(response) and "Handover" not in main(response)
    assert (
        client.post(ack_url(ticket, note), {"expected_revision": seen(ticket)}).status_code == 403
    )
    with pytest.raises(PermissionDenied):
        services.add_entry(
            actor=clinic_portal,
            request=ticket,
            expected_revision=seen(ticket),
            kind=EntryKind.REPLY,
            body="The clinic asks for an update.",
            handover=True,
        )


def test_emergency_only_reader_can_read_the_note_without_its_handover(
    client, agent, make_user, privacy_category, quality, join
):
    join(agent, quality)
    ticket = new_request(agent, privacy_category)
    note = flag(agent, ticket)
    emergency_reader = make_user("emergency_reader", "client_services")
    grant(emergency_reader, "use_emergency_access")
    opened(emergency_reader, ticket)
    assert_queue(client, emergency_reader)
    detail = main(client.get(detail_url(ticket)))
    assert HANDOVER in detail
    assert "Handover pending" not in detail and "Acknowledge handover" not in detail
    assert (
        client.post(ack_url(ticket, note), {"expected_revision": seen(ticket)}).status_code == 404
    )


@pytest.mark.parametrize("duplicate", [False, True], ids=["resolve-and-reopen", "close-duplicate"])
def test_resolution_clears_only_pending_notes_and_keeps_their_history(
    client, agent, make_user, category, clinic, join, duplicate
):
    ticket = new_request(agent, category, client=clinic)
    colleague = make_user("incoming_colleague", "supervisor")
    join(colleague, ticket.team)
    prior = flag(agent, ticket)
    acknowledge(colleague, ticket, prior)
    pending = flag(agent, ticket, "Confirm the clinic's next pickup window.")
    assert_queue(client, colleague, ticket)
    if duplicate:
        continuing = new_request(agent, category, client=clinic, subject="Continuing ticket")
        ongoing = flag(agent, continuing)
        services.mark_duplicate(
            actor=colleague,
            request=ticket,
            expected_revision=seen(ticket),
            continuing=continuing,
            continuing_revision=seen(continuing),
            reason="Both calls describe the same pickup.",
        )
        assert_queue(client, colleague, continuing)
        assert not ShiftHandoverEnd.objects.filter(handover_id=ongoing.pk).exists()
    else:
        services.change_status(
            actor=colleague,
            request=ticket,
            expected_revision=seen(ticket),
            status=Status.RESOLVED,
            summary="The clinic confirmed the pickup.",
        )
        services.change_status(
            actor=colleague,
            request=ticket,
            expected_revision=seen(ticket),
            status=Status.OPEN,
            reason="The clinic has another pickup question.",
        )
        assert_queue(client, colleague)
    assert (
        ShiftHandoverEnd.objects.get(handover_id=prior.pk).outcome == HandoverOutcome.ACKNOWLEDGED
    )
    cleared = ShiftHandoverEnd.objects.get(handover_id=pending.pk)
    assert (cleared.outcome, cleared.actor_id) == (HandoverOutcome.CLEARED, colleague.pk)
    assert events(ticket, "cleared").get().after == {"entry_id": pending.pk}
    detail = main(client.get(detail_url(ticket)))
    assert "Handover acknowledged by incoming_colleague" in detail
    assert "Handover cleared on resolution by incoming_colleague" in detail
    assert "Acknowledge handover" not in detail
    history = main(client.get(reverse("desk:request-history", args=[ticket.pk])))
    assert all(
        f"Ticket handover {phase}" in history for phase in ("flagged", "acknowledged", "cleared")
    )


def test_handover_records_are_immutable_and_acknowledgement_and_audit_are_atomic(
    agent, make_user, category, join, monkeypatch
):
    ticket = new_request(agent, category)
    reader = make_user("handover_reader", "technical")
    join(reader, ticket.team)
    note = flag(agent, ticket)
    revision = seen(ticket)
    with monkeypatch.context() as patched:

        def fail_recording(**event):
            assert event["action"] == "request.handover_acknowledged"
            raise RuntimeError("Synthetic audit failure.")

        patched.setattr(services, "record_event", fail_recording)
        with pytest.raises(RuntimeError, match="Synthetic"):
            acknowledge(reader, ticket, note)
    assert not ShiftHandoverEnd.objects.filter(handover_id=note.pk).exists()
    assert not events(ticket, "acknowledged").exists()
    assert seen(ticket) == revision

    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        ShiftHandover.objects.filter(entry=note).update(entry=note)
    acknowledge(reader, ticket, note)
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        ShiftHandoverEnd.objects.filter(handover_id=note.pk).delete()
    with pytest.raises(IntegrityError), transaction.atomic():
        ShiftHandoverEnd.objects.create(
            handover_id=note.pk, actor=agent, outcome=HandoverOutcome.CLEARED
        )


@pytest.mark.django_db(transaction=True)
def test_two_acknowledgements_of_the_same_note_have_one_winner(agent, make_user, category, join):
    ticket = new_request(agent, category)
    first = make_user("first_oncoming_colleague", "technical")
    second = make_user("second_oncoming_colleague", "technical")
    join(first, ticket.team)
    join(second, ticket.team)
    note = flag(agent, ticket)
    revision = seen(ticket)
    with transaction.atomic():
        acknowledge(first, ticket, note, revision)
        contender = Session(lambda: acknowledge(second, ticket, note, revision)).start()
        waiting = contender.waiting_or_ended()
    assert waiting == "waiting", contender.error
    assert contender.join() == "refused", contender.error
    assert contender.error.code == "stale"
    assert ShiftHandoverEnd.objects.get(handover_id=note.pk).actor_id == first.pk
    assert events(ticket, "acknowledged").count() == 1
