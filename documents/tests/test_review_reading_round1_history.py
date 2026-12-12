"""Reading history on PostgreSQL and the records left by ordinary, synthetic reading workflows."""

import hashlib
import json
import logging
from datetime import timedelta

import pytest
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import SignInEvent
from core import signoffs
from core.models import AuditEvent, SignOff
from documents import reading, services
from documents.models import ReadingAssignment, ReadingRequest
from documents.tests.conftest import signed_submission
from jobs.models import Notice
from teams.models import TeamMembership
from teams.services import add_member

from .conftest import PASSWORD
from .test_reading_requests import ack, assign, remove
from .test_reviews import approve, fresh, in_effect, new_document, schedule, submit, upload

pytestmark = pytest.mark.django_db


@pytest.fixture
def doc(module_on, lead, team):
    return new_document(lead, team, number="SOP-ROUND1-41")


@pytest.fixture
def effective(lead, director, doc, pdf):
    return in_effect(lead, director, doc, pdf)


def test_removed_assignment_keeps_the_id_in_its_audit_events(doc, lead, tech):
    assignment, _ = assign(lead, doc, person=tech)
    removed = remove(lead, doc, assignment)
    original_event = AuditEvent.objects.get(action="document.reading_unassigned")
    assert original_event.before["assignment"] == removed.pk
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE documents_readingassignment SET id = %s WHERE id = %s",
            [removed.pk + 1, removed.pk],
        )
    assert ReadingAssignment.objects.get(pk=original_event.before["assignment"]).removed_at


def test_signed_request_keeps_the_id_in_the_signed_content(doc, effective, lead, tech):
    assign(lead, doc, person=tech)
    signed_request = ack(tech, doc, effective)
    signed_id = signoffs.signed(signed_request.sign_off)["record_id"]
    event = AuditEvent.objects.get(action="document.reading_acknowledged")
    assert signed_request.pk == signed_id == int(event.object_id)
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE documents_readingrequest SET id = %s WHERE id = %s",
            [signed_request.pk + 1, signed_request.pk],
        )
    assert ReadingRequest.objects.get(pk=signed_id).sign_off_id == signed_request.sign_off_id


@pytest.mark.parametrize("reason", ["", " \t\n"], ids=["empty", "whitespace"])
def test_removal_needs_a_reason_on_the_database_row(doc, lead, tech, reason):
    assignment, _ = assign(lead, doc, person=tech)
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            """UPDATE documents_readingassignment
               SET removed_at = %s, removed_by_id = %s, removal_reason = %s
               WHERE id = %s""",
            [timezone.now(), lead.pk, reason, assignment.pk],
        )
    assert fresh(assignment).removed_at is None


def test_database_checks_targets_removers_and_request_creation(
    doc, effective, team, lead, tech, agent
):
    assignment, _ = assign(lead, doc, person=tech)
    request = ReadingRequest.objects.get(version=effective, person=tech)
    cases = [
        (
            """INSERT INTO documents_readingassignment
               (document_id, team_id, person_id, added_by_id, added_at, removal_reason)
               VALUES (%s, %s, %s, %s, %s, '')""",
            [doc.pk, team.pk, agent.pk, lead.pk, timezone.now()],
            "document_reading_one_target",
        ),
        (
            "UPDATE documents_readingassignment SET removed_by_id = %s WHERE id = %s",
            [lead.pk, assignment.pk],
            "document_reading_removal_complete",
        ),
        (
            "UPDATE documents_readingassignment SET added_by_id = %s WHERE id = %s",
            [agent.pk, assignment.pk],
            "cannot be changed",
        ),
        (
            "UPDATE documents_readingrequest SET created_at = %s WHERE id = %s",
            [request.created_at + timedelta(seconds=1), request.pk],
            "cannot be changed",
        ),
        (
            "UPDATE documents_readingrequest SET acknowledged_at = %s WHERE id = %s",
            [timezone.now(), request.pk],
            "document_reading_request_signed",
        ),
        (
            """INSERT INTO documents_readingrequest (person_id, version_id, asked_on, created_at)
               VALUES (%s, %s, %s, %s)""",
            [agent.pk, effective.pk, effective.effective_from - timedelta(days=1), timezone.now()],
            "from the day it takes effect",
        ),
        (
            "DELETE FROM documents_readingassignment WHERE id = %s",
            [assignment.pk],
            "cannot be deleted",
        ),
        (
            "DELETE FROM documents_readingrequest WHERE id = %s",
            [request.pk],
            "cannot be deleted",
        ),
    ]
    for sql, params, message in cases:
        with pytest.raises(DatabaseError, match=message), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(sql, params)
    assert fresh(assignment).person_id == tech.pk
    assert fresh(request).sign_off_id is None


@pytest.mark.confirmation
def test_reading_changes_leave_only_the_expected_records(
    client, doc, effective, lead, tech, caplog, mailoutbox
):
    caplog.set_level(logging.INFO)
    notice_count = Notice.objects.count()
    tech.first_name = "FixtureBefore"
    tech.save(update_fields=["first_name"])
    password_miss = "synthetic-incorrect-review-credential"
    reason = "Synthetic rotation complete."
    assign_reason = "The assignee uses this procedure."
    read_reason = "Reviewed the document and its current version."
    client.force_login(lead)
    assigned_page = reverse("documents:reading-assign", args=[doc.pk])
    assigned = client.post(
        assigned_page,
        {
            "person": tech.pk,
            "expected_revision": fresh(doc).revision,
            "reason": assign_reason,
        },
    )
    assert assigned.status_code == 302
    assignment = ReadingAssignment.objects.get(document=doc)
    request = ReadingRequest.objects.get(person=tech, version=effective)
    client.force_login(tech)
    acknowledge_page = reverse("documents:acknowledge", args=[doc.pk, effective.pk])
    opened = client.get(acknowledge_page)
    refused = client.post(
        acknowledge_page,
        signed_submission(opened, password_miss, reason=read_reason),
    )
    assert refused.status_code == 200 and b"Incorrect password" in refused.content
    assert SignInEvent.objects.filter(user=tech, kind=SignInEvent.Kind.SIGNING_REFUSED).count() == 1
    assert not AuditEvent.objects.filter(action="document.reading_acknowledged").exists()
    signed = client.post(
        acknowledge_page,
        signed_submission(refused, reason=read_reason),
    )
    assert signed.status_code == 302
    tech.first_name = "FixtureAfter"
    tech.save(update_fields=["first_name"])
    client.force_login(lead)
    removed_page = reverse("documents:reading-remove", args=[doc.pk, assignment.pk])
    removed = client.post(
        removed_page, {"expected_revision": fresh(doc).revision, "reason": reason}
    )
    assert removed.status_code == 302
    request.refresh_from_db()
    signature = request.sign_off
    target = {"assignment": assignment.pk, "person": tech.pk, "team": None}
    expected = {
        "document.reading_assigned": (
            lead,
            {},
            {**target, "name": "FixtureBefore"},
            assign_reason,
            assigned,
            doc,
        ),
        "document.reading_asked": (
            lead,
            {},
            {
                "version": effective.pk,
                "people": [tech.pk],
                "asked_on": request.asked_on.isoformat(),
                "because": "assigned",
                "assignment": assignment.pk,
            },
            assign_reason,
            assigned,
            doc,
        ),
        "document.reading_acknowledged": (
            tech,
            {},
            {
                "document": doc.pk,
                "version": effective.pk,
                "sign_off": signature.pk,
                "meaning": "acknowledged",
                "signer_roles": signature.signer_roles,
                "signed_at": signature.signed_at.isoformat(),
                "checksum": hashlib.sha256(signature.content.encode()).hexdigest(),
            },
            read_reason,
            signed,
            request,
        ),
        "document.reading_unassigned": (
            lead,
            {**target, "name": "FixtureAfter"},
            {},
            reason,
            removed,
            doc,
        ),
    }
    changes = list(AuditEvent.objects.filter(action__startswith="document.reading_"))
    assert len(changes) == len(expected)
    for event in changes:
        actor, before, after, why, response, obj = expected[event.action]
        assert (event.actor_id, event.before, event.after, event.reason) == (
            actor.pk,
            before,
            after,
            why,
        )
        assert (event.object_type, event.object_id) == (obj._meta.label_lower, str(obj.pk))
        assert response["X-Request-ID"] == event.request_ref
    assert signoffs.intact(signature)
    assert signature.request_ref == signed["X-Request-ID"]
    assert signature.signer_name == "FixtureBefore"
    assert signoffs.signed(signature)["record"] == reading.reading_facts(doc, effective)

    all_events = json.dumps(list(AuditEvent.objects.values("before", "after", "reason")))
    for value in (PASSWORD, tech.password, password_miss, tech.email):
        assert value not in all_events and value not in signature.content
    assert any(record.name == "lab_ops.request" for record in caplog.records)
    for value in (
        PASSWORD,
        tech.password,
        password_miss,
        tech.email,
        reason,
        doc.number,
        doc.title,
    ):
        assert value not in caplog.text
    assert not mailoutbox
    assert Notice.objects.count() == notice_count


def test_reading_audit_failure_rolls_back_membership_and_schedule(
    doc, effective, lead, director, tech, agent, team, pdf, monkeypatch
):
    assign(lead, doc, team=team)
    assign(lead, doc, person=tech)
    next_version = upload(lead, doc, pdf, label="2")
    submit(lead, doc, next_version)
    approve(director, doc, next_version)
    revision = fresh(doc).revision
    audit_count = AuditEvent.objects.count()
    real_event = reading.record_event

    def fail_after_recording(**kwargs):
        real_event(**kwargs)
        raise RuntimeError("simulated reading audit failure")

    with monkeypatch.context() as patch:
        patch.setattr(reading, "record_event", fail_after_recording)
        with pytest.raises(RuntimeError, match="simulated reading audit failure"):
            add_member(actor=lead, team=team, user=agent)
        assert not TeamMembership.objects.filter(team=team, user=agent).exists()
        assert not ReadingRequest.objects.filter(person=agent).exists()
        with pytest.raises(RuntimeError, match="simulated reading audit failure"):
            schedule(lead, doc, next_version, services.laboratory_today())
        assert fresh(doc).revision == revision
        assert fresh(effective).retired_on is None and fresh(next_version).effective_from is None
        assert not ReadingRequest.objects.filter(version=next_version).exists()
        assert AuditEvent.objects.count() == audit_count

    add_member(actor=lead, team=team, user=agent)
    schedule(lead, doc, next_version, services.laboratory_today())
    asked = list(
        AuditEvent.objects.filter(action="document.reading_asked", after__version=next_version.pk)
    )
    assert len(asked) == 1
    assert asked[0].after == {
        "version": next_version.pk,
        "asked_on": fresh(next_version).effective_from.isoformat(),
        "people": sorted([tech.pk, agent.pk]),
        "because": "effective",
    }
    by_membership = AuditEvent.objects.get(action="document.reading_asked", after__because="team")
    assert by_membership.after == {
        "version": effective.pk,
        "asked_on": ReadingRequest.objects.get(
            version=effective, person=agent
        ).asked_on.isoformat(),
        "people": [agent.pk],
        "because": "team",
        "team": team.pk,
    }


def test_reading_event_failure_leaves_no_partial_assignment_signature_or_removal(
    doc, effective, lead, tech, monkeypatch
):
    revision = fresh(doc).revision
    original = reading.record_event

    def reject(action_to_fail):
        def write_event(**kwargs):
            original(**kwargs)
            if kwargs["action"] == action_to_fail:
                raise RuntimeError("synthetic audit failure")

        return write_event

    with monkeypatch.context() as patch:
        patch.setattr(reading, "record_event", reject("document.reading_asked"))
        with pytest.raises(RuntimeError, match="synthetic audit failure"):
            assign(lead, doc, person=tech)
    assert fresh(doc).revision == revision
    assert not ReadingAssignment.objects.exists() and not ReadingRequest.objects.exists()
    assert not AuditEvent.objects.filter(action__startswith="document.reading_").exists()

    assignment, _ = assign(lead, doc, person=tech)
    revision = fresh(doc).revision
    request = ReadingRequest.objects.get(person=tech, version=effective)
    with monkeypatch.context() as patch:
        patch.setattr(reading, "record_event", reject("document.reading_acknowledged"))
        with pytest.raises(RuntimeError, match="synthetic audit failure"):
            ack(tech, doc, effective)
        assert fresh(request).sign_off_id is None
        assert not SignOff.objects.filter(record_type=reading.SIGNED_RECORD).exists()
        assert not AuditEvent.objects.filter(action="document.reading_acknowledged").exists()
        patch.setattr(reading, "record_event", reject("document.reading_unassigned"))
        with pytest.raises(RuntimeError, match="synthetic audit failure"):
            remove(lead, doc, assignment)
    assert fresh(assignment).removed_at is None
    assert fresh(doc).revision == revision
    assert not AuditEvent.objects.filter(action="document.reading_unassigned").exists()
    assert ack(tech, doc, effective).sign_off_id
    assert remove(lead, doc, assignment).removed_at
