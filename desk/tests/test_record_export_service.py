"""Scope, audit and access records for the complete ticket export."""

from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest
from django.core.exceptions import PermissionDenied
from django.db import OperationalError, transaction
from django.http import Http404
from django.urls import reverse

from core import access
from core.models import AccessKind, AccessRecord, AuditEvent, RevealConfirmationRule
from desk import emergency
from desk.models import Status
from desk.record import service
from desk.record.errors import ConfirmationRequired, ExportUnavailable
from desk.selectors import openable_requests
from jobs.locks import is_lock_unavailable
from jobs.models import JobSettings
from links.services import add_link
from links.tests.conftest import PATIENT_KEY
from links.tests.conftest import lis as lis
from request_forms.tests import conftest as fixtures
from request_forms.tests.conftest import PATIENT_SENTINEL
from request_forms.tests.test_definition_consistency import other_connection
from request_forms.tests.test_values import current, staff_raise
from teams.models import TeamPolicy
from ticket_tasks.models import Task

from .test_contract import new_request, set_status
from .test_emergency_restricted import grant, opened, revoke, with_file

pytestmark = pytest.mark.django_db
ACTION = "request.record_exported"
REVEALS = ("request_form.value_revealed", "external_link.person_revealed")

capable = fixtures.capable
catalog = fixtures.catalog
logistics = fixtures.logistics
pickup_category = fixtures.pickup_category
pickup = fixtures.pickup


@pytest.fixture
def protected(capable, pickup, lis):
    ticket = staff_raise(capable, pickup, {"count": 2, "patient": PATIENT_SENTINEL})
    key, _ = add_link(
        actor=capable,
        request_id=ticket.pk,
        system=lis,
        record_type="patient",
        identifier=PATIENT_KEY,
    )
    file = with_file(capable, ticket)
    ticket.refresh_from_db()
    return ticket, current(ticket)["patient"], key, file


def _request(rf, actor):
    request = rf.post("/")
    request.user = actor
    request.session = {}
    return request


def _export(request, ticket, *, archive=False, include_patient=False):
    with BytesIO() as output:
        number = service.export_record(
            request,
            ticket.pk,
            output,
            archive=archive,
            include_patient=include_patient,
            expected_revision=ticket.revision,
        )
        assert number == ticket.number
        assert output.tell() == 0
        return output.read()


@pytest.mark.parametrize("archive", (False, True))
def test_closed_ticket_export_audits_exact_output_and_each_disclosure(
    client, capable, protected, archive
):
    ticket, answer, key, file = protected
    set_status(ticket, Status.CLOSED)
    revision = ticket.revision
    client.force_login(capable)
    response = client.post(
        reverse("desk:request-export", args=[ticket.pk]),
        {
            "format": "zip" if archive else "html",
            "include_patient": "on",
            "expected_revision": revision,
        },
    )
    assert response.status_code == 200
    event = AuditEvent.objects.get(action=ACTION)
    assert event.actor == capable and event.request_ref == response["X-Request-ID"]
    data = b"".join(response.streaming_content)
    report = data
    if archive:
        with ZipFile(BytesIO(data)) as package:
            report = package.read("record.html")
    assert PATIENT_SENTINEL.encode() in report and PATIENT_KEY.encode() in report
    ticket.refresh_from_db()
    assert ticket.revision == revision
    assert (event.object_type, event.object_id) == ("desk.servicerequest", str(ticket.pk))
    assert not event.before and not event.reason
    assert event.after == {
        "format": "zip" if archive else "html",
        "sha256": sha256(data).hexdigest(),
        "revision": revision,
        "include_patient": True,
        "entry_count": ticket.entries.count(),
        "listed_file_count": 1,
        "file_count": int(archive),
        "patient_answer_count": 1,
        "person_key_count": 1,
    }
    assert set(
        AuditEvent.objects.filter(
            actor=capable, action__in=REVEALS, request_ref=event.request_ref
        ).values_list("action", flat=True)
    ) == set(REVEALS)
    expected = {
        (AccessKind.TICKET, ""),
        (AccessKind.FORM_DETAILS, ""),
        (AccessKind.HISTORY, ""),
        (AccessKind.PATIENT_ANSWER, str(answer.pk)),
        (AccessKind.PERSON_KEY, str(key.pk)),
    }
    if archive:
        expected.add((AccessKind.FILE, str(file.pk)))
    notes = AccessRecord.objects.filter(request_ref=event.request_ref)
    assert len(notes) == len(expected)
    assert {(note.kind, note.object_id) for note in notes} == expected
    assert all(note.ticket_id == ticket.pk and note.account_id == capable.pk for note in notes)


@pytest.mark.confirmation
def test_confirmation_precedes_protected_reads_but_default_needs_no_confirmation(
    rf, capable, protected
):
    ticket, *_ = protected
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    request = _request(rf, capable)
    with pytest.raises(ConfirmationRequired):
        _export(request, ticket, include_patient=True)
    assert not access.noted(request)
    assert not AuditEvent.objects.filter(action=ACTION).exists()
    data = _export(request, ticket)
    assert PATIENT_SENTINEL.encode() not in data and PATIENT_KEY.encode() not in data
    assert not AuditEvent.objects.filter(action__in=REVEALS).exists()
    assert not AuditEvent.objects.get(action=ACTION).after["include_patient"]
    assert {note.kind for note in access.noted(request)} == {
        AccessKind.TICKET,
        AccessKind.HISTORY,
        AccessKind.FORM_DETAILS,
    }


def test_late_failure_rolls_back_all_reveals_and_the_export(rf, capable, protected, monkeypatch):
    ticket, *_ = protected
    request = _request(rf, capable)
    original = service.record_event

    def fail(**kwargs):
        original(**kwargs)
        assert AuditEvent.objects.filter(action__in=REVEALS).count() == 2
        raise RuntimeError("Synthetic audit failure")

    monkeypatch.setattr(service, "record_event", fail)
    with pytest.raises(RuntimeError, match="Synthetic audit failure"):
        _export(request, ticket, include_patient=True)
    assert not access.noted(request)
    assert not AuditEvent.objects.filter(action__in=(*REVEALS, ACTION)).exists()


def test_revision_and_current_capability_even_during_emergency_use(rf, capable, protected):
    ticket, *_ = protected
    request = _request(rf, capable)
    with_file(capable, ticket)
    with pytest.raises(ExportUnavailable, match="ticket changed"):
        _export(request, ticket, include_patient=True)
    ticket.refresh_from_db()
    revoke(capable, "view_patient_information")
    grant(capable, "use_emergency_access")
    emergency.start(
        actor=capable, ticket_id=ticket.pk, reason="other", explanation="Synthetic urgent call"
    )
    with pytest.raises(PermissionDenied):
        _export(request, ticket, archive=True, include_patient=True)
    assert not access.noted(request)
    assert not AuditEvent.objects.filter(action__in=(*REVEALS, ACTION)).exists()


def test_only_active_human_staff_may_export(rf, agent, category, make_user, clinic_portal):
    ticket = new_request(agent, category, client=clinic_portal.client)
    automated = make_user("automation", "supervisor")
    JobSettings.objects.create(system_account=automated)
    type(agent).objects.filter(pk=agent.pk).update(is_active=False)
    for user in (agent, clinic_portal, automated):
        with pytest.raises(PermissionDenied):
            _export(_request(rf, user), ticket)
    assert not AuditEvent.objects.filter(action=ACTION).exists()


@pytest.mark.parametrize("archive", (False, True))
def test_temporary_access_never_authorizes_export(
    rf, agent, category, make_user, privacy_category, quality, join, archive
):
    restricted = new_request(make_user("manager", "supervisor"), privacy_category)
    grant(agent, "use_emergency_access")
    opened(agent, restricted)
    assert openable_requests(agent).filter(pk=restricted.pk).exists()
    with pytest.raises(Http404):
        _export(_request(rf, agent), restricted, archive=archive)

    assigned = new_request(agent, category)
    join(agent, quality)
    Task.objects.create(ticket=assigned, title="Check address", team=quality, created_by=agent)
    TeamPolicy.objects.create(is_enabled=True)
    assert openable_requests(agent).filter(pk=assigned.pk).exists()
    with pytest.raises(Http404):
        _export(_request(rf, agent), assigned, archive=archive)
    assert not AuditEvent.objects.filter(action=ACTION).exists()


@pytest.mark.django_db(transaction=True)
def test_actor_ticket_template_and_current_category_are_held_through_audit(
    rf, agent, pickup, category, monkeypatch
):
    from desk.services import update_properties

    ticket = staff_raise(agent, pickup, {"count": 2})
    ticket = update_properties(
        actor=agent,
        request=ticket,
        expected_revision=ticket.revision,
        priority=ticket.priority,
        category=category,
        reason="Synthetic transfer",
    )
    original = service.record_event

    def lock(record):
        with transaction.atomic():
            type(record).objects.select_for_update(nowait=True).get(pk=record.pk)

    def check_locks(**kwargs):
        for record in agent, ticket, pickup, category:
            with pytest.raises(OperationalError) as blocked:
                other_connection(lambda record=record: lock(record))
            assert is_lock_unavailable(blocked.value)
        return original(**kwargs)

    monkeypatch.setattr(service, "record_event", check_locks)
    request = _request(rf, agent)
    _export(request, ticket)
    assert {note.kind for note in access.noted(request)} == {
        AccessKind.TICKET,
        AccessKind.FORM_DETAILS,
    }
    other_connection(lambda: lock(category))
