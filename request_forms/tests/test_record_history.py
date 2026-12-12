"""A saved ticket form is the unit of revision. Sensitive values stay outside copies."""

import csv
import io

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, transaction
from django.http import Http404
from django.urls import reverse

from core.audit import record_event
from core.history import Change, read_history
from core.models import AccessKind, AccessRecord, AuditEvent, ChangeReason, RecordRevision
from desk import emergency
from desk.models import EmergencyKind, ServiceRequest
from desk.services import update_properties
from request_forms import services
from request_forms.models import FieldKind, FieldValue, FilledForm

from .conftest import PATIENT_SENTINEL, definition_of
from .test_definition_consistency import other_connection
from .test_values import current, portal_raise, staff_raise

pytestmark = pytest.mark.django_db


def correct(ticket, actor, values, reason="", **extra):
    old = current(ticket)
    services.correct_values(
        actor=actor,
        request=ticket,
        expected_definition=definition_of(ticket),
        expected={key: old[key].pk if key in old else None for key in values},
        values=values,
        reason=reason,
        **extra,
    )


def url(ticket, action="detail"):
    return reverse(f"record_history:{action}", args=["ticket-form", ticket.pk])


def test_revisions_follow_whole_saves_and_keep_their_own_values(
    portal_user, agent, pickup, catalog
):
    item = catalog.items.get(code="TEST-BAG")
    ticket = portal_raise(portal_user, pickup, {"count": 2, "items": {item.pk: 1}})
    intake = AuditEvent.objects.get(action="request_form.filled")
    assert intake.actor == portal_user
    assert intake.object_id == str(ticket.filled_form.pk)
    reason = ChangeReason.objects.create(text="Dispatch called back.")
    correct(ticket, agent, {"count": 4, "courier": "Route 2"}, reason)
    edited = AuditEvent.objects.get(action="request_form.values_changed")
    assert edited.actor == agent
    assert set(edited.after["value_ids"]) == {
        current(ticket)[key].pk for key in ("count", "courier")
    }
    reason.active = False
    reason.text = "Updated wording"
    reason.save()
    with pytest.raises(ValidationError):
        correct(ticket, agent, {"courier": ""}, reason)
    correct(ticket, agent, {"courier": ""}, "Route cancelled.")
    pickup.fields.filter(key="count").update(label="Renamed count", is_active=False)
    history = read_history(agent, "ticket-form", ticket.pk)
    first, second, third = history.revisions
    assert not history.incomplete
    assert (first.actor, first.at, first.event_ids) == (
        portal_user.username,
        intake.occurred_at,
        (str(intake.pk),),
    )
    assert (second.actor, second.at, second.reason) == (
        agent.username,
        edited.occurred_at,
        "Dispatch called back.",
    )
    assert second.changes == (
        Change("Courier [courier]", None, "Route 2"),
        Change("Number of coolers [count]", "2", "4"),
    )
    assert third.changes == (Change("Courier [courier]", "Route 2", ""),)
    assert history.compare(1, 3) == (
        Change("Courier [courier]", None, ""),
        Change(
            "Items [items]",
            "1 × Transport bags (TEST-BAG), pack",
            "1 × Transport bags (TEST-BAG), pack",
        ),
        Change("Number of coolers [count]", "2", "4"),
    )
    assert not RecordRevision.objects.filter(family="ticket-form").exists()


def test_failed_capture_or_correction_cannot_leave_answers_without_an_event(
    monkeypatch, agent, pickup
):
    ticket = staff_raise(agent, pickup, {"count": 1})
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="change event"):
        staff_raise(agent, pickup, {"count": 2})
    with pytest.raises(RuntimeError, match="change event"):
        correct(ticket, agent, {"count": 3}, "Recounted")
    assert ServiceRequest.objects.count() == FilledForm.objects.count() == 1
    assert FieldValue.objects.get().value == "1"
    assert current(ticket)["count"].superseded_at is None
    assert not ticket.entries.filter(event_action="form_values_changed").exists()


def test_first_patient_fill_requires_a_code_and_stays_out_of_history(agent, capable, pickup):
    ticket = staff_raise(agent, pickup, {}, details_not_known=True)
    with pytest.raises(ValidationError) as exc:
        correct(ticket, capable, {"patient": PATIENT_SENTINEL}, "Checked by phone")
    assert "reason_code" in exc.value.message_dict
    assert not FieldValue.objects.exists()
    correct(
        ticket,
        capable,
        {"patient": PATIENT_SENTINEL},
        reason_code="source_record",
        patient_note="Private note",
    )
    correct(ticket, agent, {"count": 6}, "Count confirmed")
    for user in agent, capable:
        history = read_history(user, "ticket-form", ticket.pk)
        intake, count = history.revisions
        assert not intake.changes
        assert count.number == 2 and count.reason == "Count confirmed"
        assert history.compare(1, 2) == (Change("Number of coolers [count]", None, "6"),)
        assert capable.username not in repr(history)
        assert "Private note" not in repr(history)
        assert PATIENT_SENTINEL not in repr(history)


def test_page_comparison_and_exports_share_staff_projection_and_record_access(
    client, portal_user, agent, capable, pickup
):
    ticket = portal_raise(portal_user, pickup, {"count": 1, "patient": PATIENT_SENTINEL})
    correct(
        ticket,
        capable,
        {"count": 3, "patient": "Synthetic private answer", "courier": "=Route9"},
        "Dispatch confirmed",
        reason_code="typing",
        patient_note="Private correction note",
    )
    correct(ticket, agent, {"tracking": "Reclassified answer"}, "Reclassified reason")
    pickup.fields.filter(key="tracking").update(holds_patient_information=True)
    # Both the capture and current marks protect answers, even in older installations.
    pickup.fields.filter(key="patient").update(holds_patient_information=False)
    client.force_login(capable)
    page = client.get(url(ticket), {"earlier": 1, "later": 2})
    assert page.status_code == 200
    assert b"Revision comparison" in page.content
    assert len(page.context["history"].revisions) == 2
    for response in (page, client.post(url(ticket, "print")), client.post(url(ticket, "csv"))):
        assert response.status_code == 200
        assert "no-store" in response["Cache-Control"]
        body = (
            b"".join(response.streaming_content) if response.streaming else response.content
        ).decode("utf-8-sig")
        assert "Dispatch confirmed" in body and "=Route9" in body
        for hidden in (
            PATIENT_SENTINEL,
            "Synthetic private answer",
            "Private correction note",
            "Reclassified answer",
            "Reclassified reason",
            "Patient identifier",
        ):
            assert hidden not in body
    cells = list(csv.DictReader(io.StringIO(body)))
    assert any(cell["New value"] == "'=Route9" for cell in cells)
    assert (
        AccessRecord.objects.filter(
            ticket_id=ticket.pk, account=capable, kind=AccessKind.FORM_DETAILS
        ).count()
        == 3
    )
    exports = AuditEvent.objects.filter(action="record_history.exported", actor=capable)
    assert {event.after["format"] for event in exports} == {"html", "csv"}
    for event in exports:
        assert event.object_id == str(ticket.pk)
        assert "Route9" not in str(event.after) and "Dispatch confirmed" not in str(event.after)


def test_ordinary_staff_scope_only_even_with_emergency_access(
    client, portal_user, outsider, agent, pickup
):
    ticket = portal_raise(portal_user, pickup, {"count": 2})
    for user in portal_user, outsider:
        with pytest.raises(PermissionDenied):
            read_history(user, "ticket-form", ticket.pk)
        client.force_login(user)
        assert client.get(url(ticket)).status_code == 403
        assert client.post(url(ticket, "csv")).status_code == 403
    pickup.category.is_restricted = True
    pickup.category.save()
    agent.user_permissions.add(
        Permission.objects.get(codename="use_emergency_access", content_type__app_label="accounts")
    )
    emergency.start(
        actor=agent,
        ticket_id=ticket.pk,
        kind=EmergencyKind.RESTRICTED_TICKET,
        reason="critical_result",
        explanation="The clinic called about a delayed pickup.",
    )
    client.force_login(agent)
    page = client.get(reverse("desk:request-detail", args=[ticket.pk]))
    assert page.status_code == 200 and url(ticket) not in page.content.decode()
    assert client.get(url(ticket)).status_code == 404
    for kind in "print", "csv":
        assert client.post(url(ticket, kind)).status_code == 404
    assert not AccessRecord.objects.filter(kind=AccessKind.FORM_DETAILS).exists()
    assert not AuditEvent.objects.filter(action="record_history.exported").exists()
    with pytest.raises(Http404):
        read_history(agent, "ticket-form", ticket.pk)


def test_legacy_missing_reason_remains_unspecified(agent, pickup):
    ticket = staff_raise(agent, pickup, {"count": 2})
    # Before the reason became mandatory, adding a missing answer wrote its
    # own immutable value and grouped audit event with no per-value reason.
    filled = ticket.filled_form
    old = FieldValue.objects.create(
        filled_form=filled,
        entered_by=agent,
        value="Route 2",
        **services._copy(pickup.fields.get(key="courier")),
    )
    record_event(
        actor=agent,
        action="request_form.values_changed",
        obj=filled,
        before={"value_ids": []},
        after={
            "request_id": ticket.pk,
            "fields": [old.key],
            "value_ids": [old.pk],
            "reason_code": "",
        },
        reason=services.CORRECTION_AUDIT_REASON,
    )
    correct(ticket, agent, {"courier": "Route 3"}, "Pickup moved")
    history = read_history(agent, "ticket-form", ticket.pk)
    assert history.incomplete and history.revisions[1].partial
    assert not history.revisions[1].reason
    assert Change("Courier [courier]", "Route 2", "Route 3") in history.compare(2, 3)


def test_history_rechecks_account_and_ticket_access(agent, pickup):
    ticket = staff_raise(agent, pickup, {"count": 2})
    read_history(agent, "ticket-form", ticket.pk)
    type(agent).objects.filter(pk=agent.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        read_history(agent, "ticket-form", ticket.pk)


def test_reclassification_also_hides_a_reason_shared_across_fields(agent, pickup):
    ticket = staff_raise(agent, pickup, {"count": 3})
    correct(
        ticket, agent, {"courier": "West", "tracking": "Previously ordinary"}, "Shared explanation"
    )
    pickup.fields.filter(key="tracking").update(holds_patient_information=True)
    history = read_history(agent, "ticket-form", ticket.pk)
    assert history.revisions[-1].changes == (Change("Courier [courier]", None, "West"),)
    assert history.incomplete and history.revisions[-1].partial
    assert "Shared explanation" not in repr(history) and "Previously ordinary" not in repr(history)


def test_several_choices_do_not_merge_with_a_single_choice_containing_a_comma(agent, pickup):
    pickup.fields.filter(key="handling").update(
        kind=FieldKind.MULTIPLE_CHOICE, choices=["Red", "Blue", "Red, Blue"]
    )
    ticket = staff_raise(agent, pickup, {"count": 3, "handling": ["Red, Blue"]})
    correct(ticket, agent, {"handling": ["Red", "Blue"]}, "Separate collections")
    history = read_history(agent, "ticket-form", ticket.pk)
    assert history.revisions[-1].changes == (
        Change("Handling [handling]", "Red, Blue", "Red\nBlue"),
    )


@pytest.mark.django_db(transaction=True)
def test_history_holds_the_form_and_the_tickets_current_category_until_commit(
    agent, pickup, staff_category
):
    ticket = staff_raise(agent, pickup, {"count": 2})
    update_properties(
        actor=agent,
        request=ticket,
        expected_revision=ticket.revision,
        priority=ticket.priority,
        category=staff_category,
        reason="Move to internal review.",
    )

    def edit(record):
        with transaction.atomic():
            type(record).objects.select_for_update(nowait=True).get(pk=record.pk)

    with transaction.atomic():
        read_history(agent, "ticket-form", ticket.pk)
        for record in ticket, pickup, staff_category:
            with pytest.raises(OperationalError) as blocked:
                other_connection(lambda record=record: edit(record))
            assert blocked.value.__cause__.sqlstate == "55P03"
    other_connection(lambda: edit(staff_category))
