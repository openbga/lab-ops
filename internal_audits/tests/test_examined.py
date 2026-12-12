"""What an internal audit examined (services): who may list it and when, tickets only where the
actor may open them, nonconformances, CAPAs and controlled documents while their modules are on,
records in other systems, removal, and the audit events. Synthetic data only."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.http import Http404

from core.models import AuditEvent, LabModule
from internal_audits import selectors, services
from internal_audits.models import Audit, AuditStatus, ExaminedKind, ExaminedRecord
from internal_audits.tests.conftest import fresh, go
from nonconformance import capa_services
from nonconformance import services as nc_services

pytestmark = pytest.mark.django_db

NOTE = "Looked at the labelling of the tubes."


def refused(exc, fn, *args, **kwargs):
    with pytest.raises(exc) as info:
        fn(*args, **kwargs)
    return info.value


def examined_events(audit):
    return AuditEvent.objects.filter(
        object_type="internal_audits.audit",
        object_id=str(audit.pk),
        action__startswith="internal_audit.examined_",
    )


def add(actor, audit, kind="ticket", number="", note=NOTE, **extra):
    return go(
        services.add_examined,
        actor,
        audit,
        kind=kind,
        number=number,
        note=note,
        **extra,
        reason="Support the audit conclusions.",
    )


def record_args(lis, **changes):
    return {
        "system": lis,
        "record_type": "order",
        "identifier": "ORD-TEST-000101",
        "identifier_scheme": "",
        "display_label": "Order ORD-TEST-000101",
        "url": "",
        "note": "Checked the order's dates.",
        **changes,
    }


@pytest.fixture
def nc(sup):
    return nc_services.raise_nonconformance(
        actor=sup,
        title="Label printer jam",
        description="The printer jammed twice on the receiving bench.",
        source="equipment",
        severity="minor",
    )


@pytest.fixture
def capa(sup):
    return capa_services.raise_capa(
        actor=sup, title="Second check", problem="Handoffs need a check.", origin="audit"
    )


# --- 1. who and when ----------------------------------------------------------------------------


class TestWhoAndWhen:
    def test_an_auditor_who_stated_adds_each_kind(
        self, running, aud, make_ticket, nc, capa, make_document, lis
    ):
        ticket = make_ticket()
        document = make_document()
        rows = [
            add(aud, running, "ticket", ticket.number),
            add(aud, running, "quality", nc.number),
            add(aud, running, "quality", capa.number),
            add(aud, running, "document", document.number),
            go(
                services.link_examined_record,
                aud,
                running,
                **record_args(lis),
                reason="Cite the external evidence.",
            ),
        ]
        assert [row.kind for row in rows] == [
            ExaminedKind.TICKET,
            ExaminedKind.NONCONFORMANCE,
            ExaminedKind.CAPA,
            ExaminedKind.DOCUMENT,
            ExaminedKind.RECORD,
        ]
        assert all(row.added_by == aud and row.note for row in rows)
        assert rows[0].request == ticket and rows[1].nonconformance == nc
        assert rows[2].capa == capa and rows[3].document == document
        assert rows[4].link.identifier == "ORD-TEST-000101"
        assert examined_events(running).count() == 5

    def test_each_change_advances_the_revision_and_writes_one_event(
        self, running, aud, make_ticket
    ):
        before = fresh(running).revision
        row = add(aud, running, "ticket", make_ticket().number)
        assert fresh(running).revision == before + 1
        (event,) = examined_events(running)
        assert event.action == "internal_audit.examined_added"
        assert event.actor == aud
        assert event.after["examined_id"] == row.pk

    @pytest.mark.parametrize(
        "who", ["aud2", "sup2", "tech", "manager", "agent", "admin", "no_role", "portal"]
    )
    def test_nobody_but_a_named_auditor_adds(self, running, request, who, make_ticket):
        actor = request.getfixturevalue(who)
        ticket = make_ticket()
        before = (fresh(running).revision, ExaminedRecord.objects.count())
        refused(PermissionDenied, add, actor, running, "ticket", ticket.number)
        assert (fresh(running).revision, ExaminedRecord.objects.count()) == before

    def test_a_named_auditor_who_lost_the_grant_is_refused(self, running, aud, make_ticket):
        aud.user_permissions.clear()
        refused(PermissionDenied, add, aud, running, "ticket", make_ticket().number)
        assert not ExaminedRecord.objects.exists()

    def test_an_auditor_without_a_statement_is_refused(self, make_audit, aud, sup, make_ticket):
        audit = make_audit(auditors=[aud])
        go(
            services.state_independence,
            sup,
            audit,
            reason="The work selected is outside my responsibilities.",
        )
        audit = go(services.start, sup, audit, reason="The audit team is ready to begin.")
        error = refused(ValidationError, add, aud, audit, "ticket", make_ticket().number)
        assert services.NOT_STATED in error.messages
        assert not ExaminedRecord.objects.exists()

    def test_a_planned_audit_takes_none(self, planned_audit, sup, make_ticket):
        error = refused(ValidationError, add, sup, planned_audit, "ticket", make_ticket().number)
        assert services.examined_refusal(planned_audit) in error.messages
        assert not ExaminedRecord.objects.exists()

    @pytest.mark.parametrize("fixture", ["reported_audit", "closed_audit"])
    def test_a_reported_and_a_closed_audit_take_none(self, request, fixture, sup, make_ticket, lis):
        audit = request.getfixturevalue(fixture)
        ticket = make_ticket()
        before = ExaminedRecord.objects.filter(audit=audit).count()
        error = refused(ValidationError, add, sup, audit, "ticket", ticket.number)
        assert error.messages
        error = refused(
            ValidationError, go, services.link_examined_record, sup, audit, **record_args(lis)
        )
        assert error.messages
        assert ExaminedRecord.objects.filter(audit=audit).count() == before == 1

    def test_a_stale_revision_is_refused(self, running, aud, make_ticket):
        ticket = make_ticket()
        stale = fresh(running).revision - 1
        error = refused(
            ValidationError,
            services.add_examined,
            actor=aud,
            audit=running,
            expected_revision=stale,
            kind="ticket",
            number=ticket.number,
            note="",
        )
        assert services.STALE in error.messages
        assert not ExaminedRecord.objects.exists()

    def test_an_unknown_kind_is_refused(self, running, aud):
        error = refused(ValidationError, add, aud, running, "record", "X")
        assert "kind" in error.message_dict

    def test_the_note_is_limited_and_optional(self, running, aud, make_ticket):
        error = refused(
            ValidationError, add, aud, running, "ticket", make_ticket().number, note="x" * 1001
        )
        assert "note" in error.message_dict
        row = add(aud, running, "ticket", make_ticket(subject="Second").number, note="")
        assert row.note == ""

    def test_a_listed_record_is_not_listed_twice(self, running, aud, make_ticket):
        ticket = make_ticket()
        add(aud, running, "ticket", ticket.number)
        error = refused(ValidationError, add, aud, running, "ticket", ticket.number.lower())
        assert "number" in error.message_dict
        assert ExaminedRecord.objects.count() == 1

    def test_the_number_is_taken_in_any_usual_form(self, running, aud, make_ticket):
        ticket = make_ticket()
        row = add(aud, running, "ticket", f" {ticket.number.lower()} ")
        assert row.request == ticket

    def test_the_payload_holds_ids_and_codes_never_the_note_or_a_label(
        self, running, aud, make_ticket, nc, lis
    ):
        add(aud, running, "ticket", make_ticket().number, note="SECRETNOTE-ONE")
        add(aud, running, "quality", nc.number, note="SECRETNOTE-TWO")
        go(
            services.link_examined_record,
            aud,
            running,
            **record_args(lis, note="SECRETNOTE-THREE", display_label="SECRETLABEL"),
            reason="Cite the external evidence.",
        )
        for event in examined_events(running):
            text = f"{event.before} {event.after} {event.reason}"
            for secret in ("SECRETNOTE", "SECRETLABEL", "ORD-TEST-000101"):
                assert secret not in text


# --- 2. tickets ---------------------------------------------------------------------------------


class TestTickets:
    def test_a_restricted_ticket_in_another_team_is_a_missing_number(
        self, running, aud, make_ticket
    ):
        secret = make_ticket(restricted=True)
        missing = refused(ValidationError, add, aud, running, "ticket", "REQ-999999")
        hidden = refused(ValidationError, add, aud, running, "ticket", secret.number)
        assert hidden.message_dict == missing.message_dict
        assert services.NO_TICKET in hidden.message_dict["number"]
        assert not ExaminedRecord.objects.exists()

    def test_a_team_member_may_list_it(self, running, aud, make_ticket, quality_team):
        from teams.models import TeamMembership

        secret = make_ticket(restricted=True)
        TeamMembership.objects.create(team=quality_team, user=aud)
        assert add(aud, running, "ticket", secret.number).request == secret

    def test_a_supervisor_lists_a_restricted_ticket(self, running, sup, make_ticket):
        secret = make_ticket(restricted=True)
        assert add(sup, running, "ticket", secret.number).request == secret

    def test_a_number_that_is_not_a_ticket_number_is_a_missing_number(self, running, aud):
        for typed in ("", "abc", "0", "NC-000001"):
            error = refused(ValidationError, add, aud, running, "ticket", typed)
            assert error.message_dict == {"number": [services.NO_TICKET]}

    def test_the_ticket_numbers_forms(self):
        assert services.ticket_number("req-12") == "REQ-000012"
        assert services.ticket_number("12") == "REQ-000012"
        assert services.ticket_number(" REQ-000012 ") == "REQ-000012"
        assert services.ticket_number("0") is None

    def test_examined_rows_hide_a_ticket_the_reader_cannot_open(
        self, running, sup, aud2, make_ticket
    ):
        ordinary, secret = make_ticket(), make_ticket(restricted=True, subject="Second")
        add(sup, running, "ticket", ordinary.number)
        add(sup, running, "ticket", secret.number)
        assert {row.request_id for row in selectors.examined_rows(sup, running)} == {
            ordinary.pk,
            secret.pk,
        }
        assert [row.request_id for row in selectors.examined_rows(aud2, running)] == [ordinary.pk]

    def test_the_facts_list_a_ticket_only_for_a_reader_who_may_open_it(
        self, running, sup, aud2, make_ticket
    ):
        ordinary, secret = make_ticket(), make_ticket(restricted=True, subject="Second")
        add(sup, running, "ticket", ordinary.number)
        add(sup, running, "ticket", secret.number)
        numbers = lambda reader: [  # noqa: E731
            item["number"] for item in services.report_facts(running, reader)["examined"]
        ]
        assert numbers(sup) == [ordinary.number, secret.number]
        assert numbers(aud2) == [ordinary.number]
        assert numbers(None) == []

    def test_removing_a_ticket_the_actor_cannot_open_is_not_found(
        self, running, sup, aud, make_ticket
    ):
        secret = make_ticket(restricted=True)
        row = add(sup, running, "ticket", secret.number)
        error = refused(
            Http404, go, services.remove_examined, aud, running, examined=row, reason="No."
        )
        assert error is not None
        assert fresh(row).removed_at is None

    def test_a_ticket_the_actor_lost_access_to_is_refused_the_same_way(
        self, running, aud, make_ticket
    ):
        ticket = make_ticket()
        from desk import selectors as desk_selectors  # noqa: F401
        from taxonomy.models import RequestCategory

        RequestCategory.objects.filter(pk=ticket.category_id).update(is_restricted=True)
        error = refused(ValidationError, add, aud, running, "ticket", ticket.number)
        assert error.message_dict == {"number": [services.NO_TICKET]}


# --- 3. nonconformances, CAPAs and documents ----------------------------------------------------


class TestQualityRecordsAndDocuments:
    def test_a_nonconformance_or_capa_number_must_exist(self, running, aud):
        for typed in ("NC-999999", "CAPA-999999"):
            assert (
                "number"
                in refused(ValidationError, add, aud, running, "quality", typed).message_dict
            )
        assert (
            "number" in refused(ValidationError, add, aud, running, "quality", "junk").message_dict
        )

    def test_the_nonconformance_module_off_refuses_with_the_message(self, running, aud, nc):
        LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
        error = refused(ValidationError, add, aud, running, "quality", nc.number)
        assert services.NC_OFF_EXAMINED in error.messages
        assert not ExaminedRecord.objects.exists()

    def test_the_documents_module_off_refuses_with_the_message(
        self, running, aud, make_document, docs_on
    ):
        document = make_document()
        LabModule.objects.filter(key="documents").update(is_enabled=False)
        error = refused(ValidationError, add, aud, running, "document", document.number)
        assert services.DOCUMENTS_OFF in error.messages

    def test_the_documents_module_never_switched_on_refuses_too(self, running, aud):
        error = refused(ValidationError, add, aud, running, "document", "SOP-TEST-001")
        assert services.DOCUMENTS_OFF in error.messages

    def test_a_document_records_the_version_in_effect_today(self, running, aud, make_document):
        document = make_document()
        row = add(aud, running, "document", document.number.lower())
        assert row.document == document
        assert row.version is not None and row.version.label == "3"
        assert row.version.document_id == document.pk
        (event,) = examined_events(running)
        assert event.after["version_id"] == row.version_id

    def test_a_document_with_no_version_in_effect_records_none(self, running, aud, make_document):
        document = make_document(effective=False)
        row = add(aud, running, "document", document.number)
        assert row.version is None
        assert services.report_facts(running, aud)["examined"][0]["version"] == ""

    def test_an_unknown_document_and_a_blank_number_are_refused(self, running, aud, make_document):
        make_document()
        for typed in ("SOP-NOPE", ""):
            assert (
                "number"
                in refused(ValidationError, add, aud, running, "document", typed).message_dict
            )

    def test_removing_a_quality_record_or_document_needs_its_module(
        self, running, aud, nc, make_document
    ):
        nc_row = add(aud, running, "quality", nc.number)
        doc_row = add(aud, running, "document", make_document().number)
        LabModule.objects.filter(key__in=["nonconformance", "documents"]).update(is_enabled=False)
        assert (
            services.NC_OFF_EXAMINED
            in refused(
                ValidationError,
                go,
                services.remove_examined,
                aud,
                running,
                examined=nc_row,
                reason="x",
            ).messages
        )
        assert (
            services.DOCUMENTS_OFF
            in refused(
                ValidationError,
                go,
                services.remove_examined,
                aud,
                running,
                examined=doc_row,
                reason="x",
            ).messages
        )
        assert fresh(nc_row).removed_at is None and fresh(doc_row).removed_at is None


# --- 4. records in other systems ----------------------------------------------------------------


class TestRecordsInOtherSystems:
    @pytest.mark.parametrize("record_type", ["patient", "participant", "donor"])
    def test_person_level_types_are_refused_by_the_service(self, running, aud, lis, record_type):
        error = refused(
            ValidationError,
            go,
            services.link_examined_record,
            aud,
            running,
            **record_args(lis, record_type=record_type),
        )
        assert "record_type" in error.message_dict
        assert not ExaminedRecord.objects.exists()

    def test_the_database_refuses_a_person_level_link_even_by_raw_insert(
        self, running, aud, lis, sup
    ):
        from django.db import DatabaseError

        from links.models import ExternalRecordLink

        link = ExternalRecordLink.objects.create(
            system=lis,
            record_type="patient",
            identifier="PT-TEST-1",
            display_label="PT-TEST-1",
            is_person=True,
            created_by=sup,
        )
        with pytest.raises(DatabaseError, match="person-level"):
            ExaminedRecord.objects.create(audit=running, kind="record", link=link, added_by=aud)

    def test_an_inactive_system_is_refused(self, running, aud, lis):
        lis.is_active = False
        lis.save()
        error = refused(
            ValidationError, go, services.link_examined_record, aud, running, **record_args(lis)
        )
        assert "system" in error.message_dict

    def test_an_existing_link_is_reused_and_a_second_listing_refused(self, running, aud, lis):
        from links.models import ExternalRecordLink

        first = go(
            services.link_examined_record,
            aud,
            running,
            **record_args(lis),
            reason="Cite the external evidence.",
        )
        count = ExternalRecordLink.objects.count()
        error = refused(
            ValidationError,
            go,
            services.link_examined_record,
            aud,
            running,
            **record_args(lis, display_label="Another label"),
        )
        assert "identifier" in error.message_dict
        assert ExternalRecordLink.objects.count() == count
        go(services.remove_examined, aud, running, examined=first, reason="Listed by mistake.")
        again = go(
            services.link_examined_record,
            aud,
            running,
            **record_args(lis),
            reason="Cite the external evidence.",
        )
        assert again.link_id == first.link_id and again.pk != first.pk
        assert ExternalRecordLink.objects.count() == count
        assert again.link.display_label == "Order ORD-TEST-000101"

    def test_who_and_when_apply_to_records_too(self, running, aud2, planned_audit, sup, lis):
        refused(
            PermissionDenied,
            go,
            services.link_examined_record,
            aud2,
            running,
            **record_args(lis),
        )
        refused(
            ValidationError,
            go,
            services.link_examined_record,
            sup,
            planned_audit,
            **record_args(lis),
        )

    def test_the_database_keeps_an_examined_links_record_type(self, running, aud, lis):
        from django.db import DatabaseError, transaction

        from links.models import ExternalRecordLink

        row = go(
            services.link_examined_record,
            aud,
            running,
            **record_args(lis),
            reason="Cite the external evidence.",
        )
        with pytest.raises(DatabaseError, match="keeps its record type"):
            with transaction.atomic():
                ExternalRecordLink.objects.filter(pk=row.link_id).update(record_type="sample")
        with pytest.raises(DatabaseError, match="keeps its record type"):
            with transaction.atomic():
                ExternalRecordLink.objects.filter(pk=row.link_id).update(
                    record_type="patient", is_person=True, url=""
                )
        # Another link, never examined, may change its type; a label may change on this one.
        ExternalRecordLink.objects.filter(pk=row.link_id).update(display_label="Renamed")
        assert fresh(row).link.record_type == "order"


# --- 5. removal ---------------------------------------------------------------------------------


class TestRemoval:
    @pytest.fixture
    def listed(self, running, aud, make_ticket):
        return add(aud, running, "ticket", make_ticket().number)

    def test_a_reason_is_required(self, running, aud, listed):
        for reason in ("", "   "):
            error = refused(
                ValidationError,
                go,
                services.remove_examined,
                aud,
                running,
                examined=listed,
                reason=reason,
            )
            assert error.messages
        assert fresh(listed).removed_at is None

    def test_a_removed_row_is_kept_with_who_when_and_why(self, running, aud, sup, listed):
        before = fresh(running).revision
        row = go(services.remove_examined, sup, running, examined=listed, reason="Wrong ticket.")
        kept = fresh(listed)
        assert kept.removed_by == sup and kept.removed_at is not None
        assert kept.removal_reason == "Wrong ticket." and row.pk == kept.pk
        assert fresh(running).revision == before + 1
        assert not services.live_examined(running).exists()
        assert ExaminedRecord.objects.filter(pk=listed.pk).exists()
        assert (
            examined_events(running)
            .filter(action="internal_audit.examined_removed", reason="Wrong ticket.")
            .exists()
        )

    def test_removing_again_is_refused_as_gone(self, running, aud, listed):
        go(services.remove_examined, aud, running, examined=listed, reason="Wrong ticket.")
        error = refused(
            ValidationError,
            go,
            services.remove_examined,
            aud,
            running,
            examined=listed,
            reason="Again.",
        )
        assert services.EXAMINED_GONE in error.messages
        assert fresh(listed).removal_reason == "Wrong ticket."

    def test_a_removed_record_can_be_listed_again(self, running, aud, listed):
        go(services.remove_examined, aud, running, examined=listed, reason="Wrong ticket.")
        again = add(aud, running, "ticket", listed.request.number)
        assert again.pk != listed.pk

    def test_only_a_named_auditor_who_stated_removes(self, running, aud2, tech, listed):
        for actor in (aud2, tech):
            refused(
                PermissionDenied,
                go,
                services.remove_examined,
                actor,
                running,
                examined=listed,
                reason="No.",
            )

    def test_a_row_of_another_audit_is_not_found(self, running, aud, sup, listed, make_audit):
        other = make_audit()
        go(
            services.state_independence,
            sup,
            other,
            reason="The work selected is outside my responsibilities.",
        )
        other = go(services.start, sup, other, reason="The audit team is ready to begin.")
        refused(Http404, go, services.remove_examined, sup, other, examined=listed, reason="No.")
        refused(Http404, go, services.remove_examined, sup, other, examined=10**9, reason="No.")

    def test_a_reported_audit_refuses_removal(self, reported_audit, sup):
        row = ExaminedRecord.objects.filter(audit=reported_audit).first()
        error = refused(
            ValidationError,
            go,
            services.remove_examined,
            sup,
            reported_audit,
            examined=row,
            reason="Too late.",
        )
        assert services.PLAN_FROZEN in error.messages
        assert fresh(row).removed_at is None

    def test_the_removal_payload_has_no_note(self, running, aud, listed):
        go(services.remove_examined, aud, running, examined=listed, reason="Wrong ticket.")
        event = examined_events(running).get(action="internal_audit.examined_removed")
        assert NOTE not in str(event.before) and NOTE not in str(event.after)


def test_an_audit_not_in_progress_has_a_refusal_text(running, planned_audit):
    assert services.examined_refusal(running) == ""
    assert services.examined_refusal(planned_audit)
    assert Audit.objects.filter(status=AuditStatus.IN_PROGRESS).count() == 1
    assert connection.vendor == "postgresql"
