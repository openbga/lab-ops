"""Evidence on a CAPA action (files and records in other systems that show it was done): who adds,
links, removes and withdraws, the states that allow it, the revision and the change history, what
the database refuses, the migration that cannot be reversed while evidence exists, every address
for every audience, the forms and the CAPA page that show it, what a signed closing holds of it
(and the closings signed before evidence existed), the link page and the seed. All data is
synthetic."""

import copy
import hashlib
import json
import uuid

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.http import Http404
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from accounts import confirmation
from attachments import scanning
from attachments.inspection import inspect_bytes
from attachments.models import ScanRequest
from core import access, signoffs
from core.models import AuditEvent, LabModule, SignOffMeaning
from links import services as link_services
from links.models import ExternalRecordLink, ExternalSystem
from nonconformance import capa_selectors, capa_services, signing
from nonconformance import services as nc_services
from nonconformance.models import (
    CEILING_BYTES,
    Capa,
    CapaAction,
    CapaClosing,
    CapaEvidenceDownload,
    CapaEvidenceFile,
    CapaEvidenceFileBlob,
    CapaEvidenceLink,
    CapaStatus,
    NonconformanceClosing,
)
from nonconformance.tests.conftest import PASSWORD, starter_lis
from nonconformance.tests.pages import assert_counted_panel
from nonconformance.tests.test_capa_services import (
    CLOSED,
    STALE,
    add,
    approve,
    audit_count,
    check,
    close,
    cur,
    finish,
    fresh,
    investigate,
    rev,
    status,
    submit,
    verify,
)
from nonconformance.tests.test_capa_services import ctx as ctx
from nonconformance.tests.test_capa_services import helper as helper
from nonconformance.tests.test_signed_closing import (
    NOTE,
    NcKind,
    failed_signings,
    hidden,
    nothing_signed,
    page_of,
)

pytestmark = pytest.mark.django_db

LOG = b"18:00 4.4 C\n20:00 5.1 C\n22:00 6.3 C\n"
NAME = "training-sheet.txt"
DESCRIPTION = "Signed training sheet for the receiving bench"
LABEL = "Pickup shipment 42"
IDENTIFIER = "SHP-SYN-000042"
SECRETS = (NAME, "second-sheet.txt", DESCRIPTION, LABEL, IDENTIFIER, "Pickup 43", "SHP-SYN-000043")


def text(response):
    return response.content.decode()


def main(response):
    html = text(response)
    return html[html.index("<main") : html.index("</main>")]


def log_file(name=NAME, data=LOG):
    return inspect_bytes(name, data)


def upload(name=NAME, data=LOG):
    return SimpleUploadedFile(name, data, content_type="text/plain")


@pytest.fixture
def lis(db):
    return starter_lis()


@pytest.fixture
def manager(make_user):
    return make_user("elsewhere", "account_manager")


# ------------------------------------------------------------------------------ the world


def planned(c):
    """A CAPA whose one action (`tech`'s) waits for approval."""
    investigate(c)
    c.action = add(c, description="Retrain the receiving bench.")
    return c


def opened(c, second=False):
    """An approved plan: `c.action` (`tech`'s) open and, with `second`, `c.second` (`helper`'s)."""
    investigate(c)
    c.action = add(c, description="Retrain the receiving bench.")
    c.second = add(c, description="Reprint the label template.", owner=c.helper) if second else None
    submit(c)
    approve(c)
    c.action = fresh(c.action)
    if second:
        c.second = fresh(c.second)
    return c


@pytest.fixture
def world(ctx, lis, manager):  # noqa: F811
    ctx.manager = manager
    return opened(ctx)


def add_files(c, actor=None, *, action=None, files=None, description=DESCRIPTION, revision=None):
    return capa_services.add_evidence_files(
        reason="Document the completed work.",
        actor=actor or c.tech,
        capa=cur(c),
        expected_revision=rev(c) if revision is None else revision,
        action=action or c.action,
        description=description,
        files=[log_file()] if files is None else files,
    )


def link_record(c, actor=None, *, action=None, revision=None, **over):
    values = {
        "system": ExternalSystem.objects.get(key="lis"),
        "record_type": "shipment",
        "identifier": IDENTIFIER,
        "display_label": LABEL,
    }
    values.update(over)
    return capa_services.link_evidence_record(
        reason="Include the supporting record.",
        actor=actor or c.tech,
        capa=cur(c),
        expected_revision=rev(c) if revision is None else revision,
        action=action or c.action,
        **values,
    )


def unlink(c, row, actor=None, *, reason="Linked to the wrong action.", revision=None):
    return capa_services.unlink_evidence_record(
        actor=actor or c.tech,
        capa=cur(c),
        expected_revision=rev(c) if revision is None else revision,
        evidence_link=row,
        reason=reason,
    )


def withdraw(c, evidence_file, actor=None, *, reason="It names a patient.", revision=None):
    return capa_services.withdraw_evidence_file(
        actor=actor or c.lead,
        capa=cur(c),
        expected_revision=rev(c) if revision is None else revision,
        evidence_file=evidence_file,
        reason=reason,
    )


def orm_link(c, action=None, identifier="SHP-SYN-000077"):
    """An evidence record written past the service: how a state that refuses one holds one."""
    link = ExternalRecordLink.objects.create(
        system=ExternalSystem.objects.get(key="lis"),
        record_type="shipment",
        identifier=identifier,
        display_label="Direct " + identifier,
        created_by=c.agent,
    )
    return CapaEvidenceLink.objects.create(action=action or c.action, link=link, added_by=c.agent)


def orm_file(c, action=None):
    item = log_file()
    stored = CapaEvidenceFile.objects.create(
        action=action or c.action,
        description=DESCRIPTION,
        original_name=item.name,
        extension=item.extension,
        content_type=item.content_type,
        size=item.size,
        sha256=item.sha256,
        added_by=c.agent,
    )
    CapaEvidenceFileBlob.objects.create(file=stored, data=item.data)
    return stored


def counts():
    return (
        CapaEvidenceFile.objects.count(),
        CapaEvidenceFileBlob.objects.count(),
        CapaEvidenceLink.objects.count(),
        audit_count(),
    )


def event_of(name):
    return AuditEvent.objects.filter(action=name).order_by("-occurred_at").first()


def free_of(event, *secrets):
    """Whether nothing of the event's values (not its reason) holds any of `secrets`."""
    shown = json.dumps([event.before, event.after], default=str)
    return not any(secret in shown for secret in (secrets or SECRETS))


def finished(c, action=None, actor=None):
    return finish(c, action=action, actor=actor or c.tech)


# ------------------------------------------------------------------------------ adding files


def test_adding_files_stores_each_file_and_advances_the_revision_once(world):
    before = rev(world)
    stored = add_files(
        world, files=[log_file(NAME), log_file("second-sheet.txt", LOG + b"23:00 7.0 C\n")]
    )
    assert rev(world) == before + 1
    assert [row.original_name for row in stored] == [NAME, "second-sheet.txt"]
    for row in stored:
        row = fresh(row)
        assert row.action_id == world.action.pk and row.description == DESCRIPTION
        assert row.added_by == world.tech and row.added_at is not None
        assert row.extension == "txt" and row.content_type.startswith("text/")
        assert row.scan_status == "not_scanned" and row.withdrawn_at is None
        assert row.withdrawal_reason == "" and row.withdrawn_by is None
        assert row.size == len(bytes(row.blob.data))
        assert row.sha256 == hashlib.sha256(bytes(row.blob.data)).hexdigest()
    assert bytes(fresh(stored[0]).blob.data) == LOG


def test_each_added_file_writes_an_event_on_the_action_without_free_text(world):
    stored = add_files(world, files=[log_file(NAME), log_file("second-sheet.txt", LOG + b"x\n")])
    events = {
        event.after["evidence_file_id"]: event
        for event in AuditEvent.objects.filter(action="capa_action.evidence_added")
    }
    assert sorted(events) == sorted(row.pk for row in stored)
    for row in stored:
        event = events[row.pk]
        assert event.object_type == "nonconformance.capaaction"
        assert event.object_id == str(world.action.pk) and event.actor == world.tech
        assert event.before in (None, {}) and event.reason == "Document the completed work."
        assert set(event.after) == {
            "evidence_file_id",
            "size",
            "content_type",
            "sha256",
            "kind",
            "due_on",
        }
        assert event.after["evidence_file_id"] == row.pk
        assert event.after["size"] == row.size and event.after["sha256"] == row.sha256
        assert event.after["content_type"] == row.content_type
        assert event.after["kind"] == "corrective"
        assert event.after["due_on"] == world.action.due_on.isoformat()
        assert free_of(event)


def test_a_description_is_required_and_limited_and_a_file_is_needed(world):
    before = (counts(), rev(world))
    for description in ("   ", "x" * 201):
        with pytest.raises(ValidationError):
            add_files(world, description=description)
    with pytest.raises(ValidationError) as refused:
        add_files(world, files=[])
    assert "files" in refused.value.message_dict
    assert (counts(), rev(world)) == before


def test_the_person_the_owner_or_a_supervisor_adds_files(world):
    for actor in (world.tech, world.agent, world.lead, world.lead2, world.admin):
        before = rev(world)
        add_files(world, actor)
        assert rev(world) == before + 1
    assert CapaEvidenceFile.objects.count() == 5
    assert {row.added_by for row in CapaEvidenceFile.objects.all()} == {
        world.tech,
        world.agent,
        world.lead,
        world.lead2,
        world.admin,
    }


# ------------------------------------------------------------------------------ linking records


def test_linking_a_record_keeps_the_link_and_writes_an_event_without_free_text(world):
    before = rev(world)
    row = link_record(world)
    assert rev(world) == before + 1
    row = fresh(row)
    assert row.action_id == world.action.pk and row.added_by == world.tech
    assert row.removed_at is None and row.removal_reason == ""
    assert (row.link.identifier, row.link.display_label) == (IDENTIFIER, LABEL)
    assert row.link.record_type == "shipment" and not row.link.is_person
    event = event_of("capa_action.record_linked")
    assert event.object_id == str(world.action.pk) and event.actor == world.tech
    assert set(event.after) == {"evidence_link_id", "link", "record_type", "kind", "due_on"}
    assert event.after["evidence_link_id"] == row.pk
    assert event.after["link"] == str(row.link_id) and event.after["record_type"] == "shipment"
    assert event.after["kind"] == "corrective"
    assert event.after["due_on"] == world.action.due_on.isoformat()
    assert free_of(event) and event.reason == "Include the supporting record."


def test_the_person_the_owner_or_a_supervisor_links_a_record(world):
    for number, actor in enumerate((world.tech, world.agent, world.lead, world.admin)):
        before = rev(world)
        link_record(world, actor, identifier=f"SHP-SYN-9{number}", display_label=f"Run {number}")
        assert rev(world) == before + 1
    assert CapaEvidenceLink.objects.count() == 4


@pytest.mark.parametrize("record_type", ["patient", "participant", "donor"])
def test_a_person_level_record_type_is_refused(world, record_type):
    before = (counts(), rev(world), ExternalRecordLink.objects.count())
    with pytest.raises(ValidationError) as refused:
        link_record(world, record_type=record_type, identifier="PT-SYN-1", display_label="x")
    assert "record_type" in refused.value.message_dict
    assert (counts(), rev(world), ExternalRecordLink.objects.count()) == before


def test_an_unknown_record_type_or_a_blank_identifier_is_refused(world):
    before = (counts(), rev(world))
    with pytest.raises(ValidationError):
        link_record(world, record_type="anything")
    with pytest.raises(ValidationError):
        link_record(world, identifier="   ")
    assert (counts(), rev(world)) == before


def test_the_same_record_twice_on_one_action_is_refused_but_not_on_another(ctx, lis):  # noqa: F811
    opened(ctx, second=True)
    first = link_record(ctx)
    before = (counts(), rev(ctx))
    with pytest.raises(ValidationError, match=capa_services.EVIDENCE_LINKED):
        link_record(ctx)
    assert (counts(), rev(ctx)) == before
    other = link_record(ctx, ctx.lead, action=ctx.second, display_label="Another label")
    assert other.link_id == first.link_id and other.action_id == ctx.second.pk
    assert ExternalRecordLink.objects.filter(identifier=IDENTIFIER).count() == 1
    assert fresh(first.link).display_label == LABEL  # an existing link keeps its own label


def test_a_removed_record_can_be_linked_to_the_same_action_again(world):
    first = link_record(world)
    unlink(world, first)
    again = link_record(world)
    assert again.pk != first.pk and again.link_id == first.link_id
    assert CapaEvidenceLink.objects.filter(action=world.action).count() == 2
    assert (
        CapaEvidenceLink.objects.filter(action=world.action, removed_at__isnull=True).count() == 1
    )


# ------------------------------------------------------------------------------ removing a record


def test_removing_a_record_keeps_the_row_and_writes_an_event(world):
    row = link_record(world)
    before = rev(world)
    removed = unlink(world, row, actor=world.agent, reason="Linked to the wrong action.")
    assert rev(world) == before + 1
    removed = fresh(removed)
    assert removed.removed_by == world.agent and removed.removed_at is not None
    assert removed.removal_reason == "Linked to the wrong action."
    event = event_of("capa_action.record_unlinked")
    assert event.reason == "Linked to the wrong action." and event.actor == world.agent
    assert event.object_id == str(world.action.pk)
    assert set(event.before) == {"evidence_link_id", "link", "record_type", "kind", "due_on"}
    assert event.after in (None, {})
    assert free_of(event) and "wrong action" not in json.dumps([event.before, event.after])


def test_removing_an_already_removed_record_is_not_found(world):
    row = link_record(world)
    unlink(world, row)
    before = (counts(), rev(world))
    with pytest.raises(Http404):
        unlink(world, row)
    with pytest.raises(Http404):
        unlink(world, 10**9)
    assert (counts(), rev(world)) == before


def test_a_blank_reason_is_refused_when_removing(world):
    row = link_record(world)
    with pytest.raises(ValidationError):
        unlink(world, row, reason="   ")
    assert fresh(row).removed_at is None


def test_a_record_of_another_capa_is_not_found(world, lead):
    row = link_record(world)
    other = capa_services.raise_capa(
        actor=lead, title="Another", problem="Synthetic.", origin="trend", owner=world.agent
    )
    with pytest.raises(Http404):
        capa_services.unlink_evidence_record(
            actor=lead,
            capa=other,
            expected_revision=other.revision,
            evidence_link=row,
            reason="Wrong CAPA.",
        )
    assert fresh(row).removed_at is None


# ------------------------------------------------------------------------------ withdrawing


def test_a_supervisor_withdraws_a_file_with_a_reason(world):
    [stored] = add_files(world)
    before = rev(world)
    withdrawn = fresh(withdraw(world, stored, world.lead, reason="It names a patient."))
    assert rev(world) == before + 1
    assert withdrawn.withdrawn_at is not None and withdrawn.withdrawn_by == world.lead
    assert withdrawn.withdrawal_reason == "It names a patient."
    assert withdrawn.sha256 == stored.sha256 and bytes(withdrawn.blob.data) == LOG
    event = event_of("capa_action.evidence_withdrawn")
    assert event.reason == "It names a patient." and event.actor == world.lead
    assert event.object_id == str(world.action.pk)
    keys = {"evidence_file_id", "size", "content_type", "sha256", "kind", "due_on", "withdrawn"}
    assert set(event.before) == set(event.after) == keys
    assert event.before["withdrawn"] is False and event.after["withdrawn"] is True
    assert free_of(event) and "names a patient" not in json.dumps([event.before, event.after])


@pytest.mark.parametrize("who", ["tech", "agent", "helper"])
def test_only_a_supervisor_withdraws(world, who):
    [stored] = add_files(world)
    before = (counts(), rev(world))
    with pytest.raises(PermissionDenied):
        withdraw(world, stored, getattr(world, who))
    assert (counts(), rev(world)) == before and fresh(stored).withdrawn_at is None
    for supervisor in ("lead", "admin"):
        withdraw(world, add_files(world)[0], getattr(world, supervisor))


def test_a_file_is_withdrawn_once(world):
    [stored] = add_files(world)
    withdraw(world, stored)
    before = (counts(), rev(world))
    with pytest.raises(ValidationError, match="already withdrawn"):
        withdraw(world, stored, world.lead2, reason="Again.")
    assert (counts(), rev(world)) == before
    assert fresh(stored).withdrawn_by == world.lead


def test_a_withdrawal_needs_a_reason_and_a_file_of_this_capa(world, lead):
    [stored] = add_files(world)
    with pytest.raises(ValidationError):
        withdraw(world, stored, reason="  ")
    assert fresh(stored).withdrawn_at is None
    other = capa_services.raise_capa(
        actor=lead, title="Another", problem="Synthetic.", origin="trend", owner=world.agent
    )
    with pytest.raises(Http404):
        capa_services.withdraw_evidence_file(
            actor=lead,
            capa=other,
            expected_revision=other.revision,
            evidence_file=stored,
            reason="Wrong CAPA.",
        )
    with pytest.raises(Http404):
        withdraw(world, 10**9)


def test_a_supervisor_withdraws_a_file_whatever_the_state_even_on_a_closed_capa(ctx, lis):  # noqa: F811
    closable(ctx)
    close(ctx)
    assert cur(ctx).status == CapaStatus.CLOSED
    stored = CapaEvidenceFile.objects.get(action=ctx.action)
    before = rev(ctx)
    withdraw(ctx, stored, ctx.lead2)
    assert rev(ctx) == before + 1 and fresh(stored).withdrawn_at is not None
    other = CapaEvidenceFile.objects.get(action=ctx.second)
    with pytest.raises(PermissionDenied):
        withdraw(ctx, other, ctx.agent)


# ------------------------------------------------------------------------------ stale revisions

CALLS = {
    "add": lambda c, revision: add_files(c, revision=revision),
    "link": lambda c, revision: link_record(c, revision=revision),
    "unlink": lambda c, revision: unlink(c, c.row, revision=revision),
    "withdraw": lambda c, revision: withdraw(c, c.stored, revision=revision),
}


@pytest.mark.parametrize("name", list(CALLS))
def test_a_stale_revision_is_refused_and_nothing_is_written(world, name):
    world.row = link_record(world, identifier="SHP-SYN-1", display_label="One")
    [world.stored] = add_files(world, description="Another")
    stale = rev(world) - 1
    before = (counts(), row_state(world), rev(world))
    with pytest.raises(ValidationError, match=STALE):
        CALLS[name](world, stale)
    assert (counts(), row_state(world), rev(world)) == before
    CALLS[name](world, rev(world))
    assert rev(world) == before[2] + 1


def row_state(c):
    return (
        list(CapaEvidenceFile.objects.order_by("pk").values()),
        list(CapaEvidenceLink.objects.order_by("pk").values()),
    )


# ------------------------------------------------------------------------------ who


@pytest.mark.parametrize("name", ["add", "link", "unlink"])
def test_staff_who_are_neither_its_person_nor_the_owner_nor_a_supervisor_are_refused(world, name):
    world.row = link_record(world, identifier="SHP-SYN-1", display_label="One")
    before = (counts(), row_state(world), rev(world))
    helper_call = {
        "add": lambda: add_files(world, world.helper),
        "link": lambda: link_record(world, world.helper, identifier="SHP-SYN-2"),
        "unlink": lambda: unlink(world, world.row, world.helper),
    }[name]
    with pytest.raises(PermissionDenied):
        helper_call()
    assert (counts(), row_state(world), rev(world)) == before


@pytest.mark.parametrize("name", ["add", "link", "unlink"])
def test_the_person_of_another_action_is_refused_while_the_person_of_this_one_is_allowed(
    ctx,  # noqa: F811
    lis,
    name,
):
    opened(ctx, second=True)  # `helper` is the person of the second action only
    ctx.row = link_record(
        ctx, ctx.helper, action=ctx.second, identifier="SHP-SYN-1", display_label="One"
    )
    call = {
        "add": lambda actor: add_files(ctx, actor, action=ctx.second),
        "link": lambda actor: link_record(ctx, actor, action=ctx.second, identifier="SHP-SYN-2"),
        "unlink": lambda actor: unlink(ctx, ctx.row, actor),
    }[name]
    with pytest.raises(PermissionDenied):
        call(ctx.tech)  # tech is the person of the first action only
    call(ctx.helper)


# ------------------------------------------------------------------------------ states


def refused_state(ctx, state):  # noqa: F811
    """A CAPA and action in `state`, with one evidence record written past the service."""
    if state == "planned":
        planned(ctx)
    elif state == "verified":
        opened(ctx)
        finished(ctx)
        verify(ctx)
    elif state == "removed":
        opened(ctx)
        capa_services.remove_action(
            actor=ctx.agent,
            capa=cur(ctx),
            expected_revision=rev(ctx),
            action=ctx.action,
            reason="Not needed.",
        )
    else:
        closable(ctx)
        close(ctx)
    return orm_link(ctx)


@pytest.mark.parametrize("state", ["planned", "verified", "removed", "closed"])
def test_no_evidence_changes_on_a_planned_verified_or_removed_action_or_a_closed_capa(
    ctx,  # noqa: F811
    lis,
    state,
):
    existing = refused_state(ctx, state)
    expected = CLOSED if state == "closed" else capa_services.NOT_EVIDENCED
    before = (counts(), rev(ctx))
    for call in (
        lambda: add_files(ctx, ctx.lead),
        lambda: link_record(ctx, ctx.lead, identifier="SHP-SYN-8"),
        lambda: unlink(ctx, existing, ctx.lead),
    ):
        with pytest.raises(ValidationError, match=expected.rstrip(".")[:30]):
            call()
    assert (counts(), rev(ctx)) == before
    assert fresh(existing).removed_at is None


def test_evidence_is_added_while_the_action_waits_for_verification(world):
    finished(world)
    assert fresh(world.action).state == "done"
    add_files(world)
    link_record(world)
    assert CapaEvidenceFile.objects.count() == 1 and CapaEvidenceLink.objects.count() == 1


def test_adding_is_allowed_again_after_not_verified_returns_the_action_to_open(world):
    finished(world)
    add_files(world)
    capa_services.verify_action(
        actor=world.lead,
        capa=cur(world),
        expected_revision=rev(world),
        action=world.action,
        result="not_verified",
        note="Missing the sheet.",
    )
    assert fresh(world.action).state == "open"
    add_files(world, files=[log_file("second-sheet.txt", LOG + b"y\n")])
    link_record(world)
    assert CapaEvidenceFile.objects.filter(action=world.action).count() == 2
    finished(world)
    verify(world)
    with pytest.raises(ValidationError):
        add_files(world)


def test_the_refusal_helper_says_why(world, lead):
    capa = cur(world)
    assert capa_services.evidence_refusal(capa, fresh(world.action)) == ""
    assert capa_services.can_add_evidence(world.tech, capa, world.action)
    assert capa_services.can_add_evidence(world.agent, capa, world.action)
    assert capa_services.can_add_evidence(lead, capa, world.action)
    assert not capa_services.can_add_evidence(world.helper, capa, world.action)
    finished(world)
    verify(world)
    assert capa_services.evidence_refusal(cur(world), fresh(world.action)) == (
        capa_services.NOT_EVIDENCED
    )


# ------------------------------------------------------------------------------ the database


def refused(statement_runner):
    with pytest.raises(DatabaseError), transaction.atomic():
        statement_runner()


def test_a_file_cannot_be_changed_or_deleted_but_one_withdrawal_is_allowed(world):
    [stored] = add_files(world)
    pk = stored.pk
    for values in (
        {"description": "Changed"},
        {"original_name": "other.txt"},
        {"sha256": "0" * 64},
        {"size": 5},
        {"scan_status": "not_scanned", "extension": "pdf"},
        {"withdrawn_at": None, "withdrawal_reason": "x"},
    ):
        refused(lambda values=values: CapaEvidenceFile.objects.filter(pk=pk).update(**values))
    refused(lambda: CapaEvidenceFile.objects.filter(pk=pk).delete())
    CapaEvidenceFile.objects.filter(pk=pk).update(
        withdrawn_at=timezone.now(), withdrawn_by=world.lead, withdrawal_reason="Wrong file."
    )
    assert fresh(stored).withdrawal_reason == "Wrong file."
    for values in (
        {"withdrawal_reason": "Changed"},
        {"withdrawn_by": world.lead2},
        {"description": "Changed"},
    ):
        refused(lambda values=values: CapaEvidenceFile.objects.filter(pk=pk).update(**values))
    refused(lambda: CapaEvidenceFile.objects.filter(pk=pk).delete())
    assert fresh(stored).description == DESCRIPTION


def test_the_database_refuses_a_withdrawal_that_is_incomplete(world):
    [stored] = add_files(world)
    refused(
        lambda: CapaEvidenceFile.objects.filter(pk=stored.pk).update(withdrawn_at=timezone.now())
    )
    assert fresh(stored).withdrawn_at is None


def test_a_files_bytes_cannot_be_changed_or_deleted(world):
    [stored] = add_files(world)
    refused(lambda: CapaEvidenceFileBlob.objects.filter(file=stored).update(data=b"changed"))
    refused(lambda: CapaEvidenceFileBlob.objects.filter(file=stored).delete())
    assert bytes(fresh(stored).blob.data) == LOG


def test_a_download_record_cannot_be_changed_or_deleted(world):
    [stored] = add_files(world)
    row = CapaEvidenceDownload.objects.create(
        account_id=world.tech.pk, capa=cur(world), file=stored, request_ref="req-1"
    )
    refused(lambda: CapaEvidenceDownload.objects.filter(pk=row.pk).update(request_ref="other"))
    refused(lambda: CapaEvidenceDownload.objects.filter(pk=row.pk).delete())
    assert CapaEvidenceDownload.objects.get(pk=row.pk).request_ref == "req-1"


def test_an_evidence_record_cannot_be_changed_or_deleted_but_one_removal_is_allowed(world):
    row = link_record(world)
    refused(lambda: CapaEvidenceLink.objects.filter(pk=row.pk).update(added_by=world.agent))
    refused(lambda: CapaEvidenceLink.objects.filter(pk=row.pk).update(action=world.action))
    refused(lambda: CapaEvidenceLink.objects.filter(pk=row.pk).delete())
    unlink(world, row)
    refused(lambda: CapaEvidenceLink.objects.filter(pk=row.pk).update(removal_reason="Changed"))
    refused(lambda: CapaEvidenceLink.objects.filter(pk=row.pk).delete())
    assert fresh(row).removal_reason == "Linked to the wrong action."


def test_the_database_refuses_an_incomplete_removal(world):
    row = link_record(world)
    refused(lambda: CapaEvidenceLink.objects.filter(pk=row.pk).update(removed_at=timezone.now()))
    assert fresh(row).removed_at is None


def test_the_database_refuses_a_person_level_record_as_evidence(world, lis):
    person = ExternalRecordLink.objects.create(
        system=lis,
        record_type="patient",
        identifier="PT-SYN-00009999",
        display_label="Patient ····9999",
        is_person=True,
        created_by=world.agent,
    )
    refused(
        lambda: CapaEvidenceLink.objects.create(
            action=world.action, link=person, added_by=world.agent
        )
    )
    refused(
        lambda: CapaEvidenceLink.objects.create(
            action=world.action, link_id=uuid.uuid4(), added_by=world.agent
        )
    )
    assert not CapaEvidenceLink.objects.exists()


def test_a_link_a_capa_action_carries_keeps_its_record_type(world):
    row = link_record(world)
    link_id = row.link_id
    for values in ({"record_type": "sample"}, {"record_type": "patient", "is_person": True}):
        refused(
            lambda values=values: ExternalRecordLink.objects.filter(pk=link_id).update(**values)
        )
    unlink(world, row)  # carried once is carried for good
    refused(lambda: ExternalRecordLink.objects.filter(pk=link_id).update(record_type="sample"))
    ExternalRecordLink.objects.filter(pk=link_id).update(display_label="Still editable")
    free = ExternalRecordLink.objects.create(
        system=ExternalSystem.objects.get(key="lis"),
        record_type="shipment",
        identifier="NOT-CARRIED",
        display_label="Not carried",
        created_by=world.agent,
    )
    ExternalRecordLink.objects.filter(pk=free.pk).update(record_type="sample")
    assert fresh(free).record_type == "sample"


def test_the_database_keeps_one_current_row_per_record_and_action(world):
    row = link_record(world)
    with pytest.raises(IntegrityError), transaction.atomic():
        CapaEvidenceLink.objects.create(action=world.action, link=row.link, added_by=world.agent)


def test_a_file_size_must_fit_the_ceiling(world):
    for size in (0, CEILING_BYTES + 1):
        with pytest.raises(IntegrityError), transaction.atomic():
            CapaEvidenceFile.objects.create(
                action=world.action,
                description="x",
                original_name="a.txt",
                extension="txt",
                content_type="text/plain",
                size=size,
                sha256="0" * 64,
                added_by=world.agent,
            )


# ------------------------------------------------------------------------------ the migration

BEFORE = [("nonconformance", "0006_signed_closings")]


def applied(name="0007_capa_evidence"):
    return (
        MigrationRecorder(connection).migration_qs.filter(app="nonconformance", name=name).exists()
    )


def table_exists(name):
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass(%s)", [name])
        return cursor.fetchone()[0] is not None


def function_exists(name):
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_proc WHERE proname = %s", [name])
        return cursor.fetchone()[0] > 0


@pytest.mark.parametrize("kind", ["file", "record"])
def test_the_migration_cannot_be_reversed_while_evidence_exists(world, kind):
    stored = add_files(world)[0] if kind == "file" else link_record(world)
    with pytest.raises(DatabaseError, match="cannot be reversed"), transaction.atomic():
        # Reversing it alters tables this test's rows still hold deferred triggers on.
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate(BEFORE)
    assert applied()
    assert table_exists("nonconformance_capaevidencefile")
    assert type(stored).objects.filter(pk=stored.pk).exists()


def test_the_migration_is_reversed_and_applied_again_when_no_evidence_exists():
    # No CAPA exists here: migration 0008, which sits after it, refuses to be reversed while a
    # CAPA has a planned check.
    head = MigrationExecutor(connection).loader.graph.leaf_nodes()
    # Past evidence that was added and never written: nothing to lose. The whole change happens
    # in one transaction, which is rolled back at the end (schema changes roll back in
    # PostgreSQL), so the database is as it was whatever the assertions find.
    with transaction.atomic():
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        try:
            MigrationExecutor(connection).migrate(BEFORE)
            assert not applied()
            for name in (
                "nonconformance_capaevidencefile",
                "nonconformance_capaevidencefileblob",
                "nonconformance_capaevidencedownload",
                "nonconformance_capaevidencelink",
            ):
                assert not table_exists(name)
            for name in ("capa_evidence_file_guard", "capa_evidence_link_guard"):
                assert not function_exists(name)
            assert function_exists("nonconformance_carried_link_guard")
            MigrationExecutor(connection).migrate(head)
            assert applied()
            for name in (
                "nonconformance_capaevidencefile",
                "nonconformance_capaevidencefileblob",
                "nonconformance_capaevidencedownload",
                "nonconformance_capaevidencelink",
            ):
                assert table_exists(name)
            for name in ("capa_evidence_file_guard", "capa_evidence_link_guard"):
                assert function_exists(name)
        finally:
            transaction.set_rollback(True)
    assert applied() and table_exists("nonconformance_capaevidencefile")


# ------------------------------------------------------------------------------ the addresses

AUDIENCES = ("admin", "lead", "agent", "tech", "manager", "no_role", "portal", "anonymous")
STAFF = {"admin", "lead", "agent", "tech", "manager"}
SUPERVISORS = {"admin", "lead"}
ADDERS = SUPERVISORS | {"agent", "tech"}  # agent owns the CAPA, tech is the action's person
GET_ONLY = {"download", "downloads"}


def route_url(c, name, **ids):
    pk = c.capa.pk
    return {
        "add": lambda: reverse("nonconformance:capa-evidence-add", args=[pk, c.action.pk]),
        "link": lambda: reverse("nonconformance:capa-evidence-link", args=[pk, c.action.pk]),
        "unlink": lambda: reverse("nonconformance:capa-evidence-unlink", args=[pk, ids["row"].pk]),
        "download": lambda: reverse(
            "nonconformance:capa-evidence-download", args=[pk, ids["stored"].pk]
        ),
        "withdraw": lambda: reverse(
            "nonconformance:capa-evidence-withdraw", args=[pk, ids["stored"].pk]
        ),
        "downloads": lambda: reverse("nonconformance:capa-evidence-downloads", args=[pk]),
    }[name]()


def sign_in(client, c, who):
    if who != "anonymous":
        client.force_login(getattr(c, who if who != "agent" else "agent"))


def posted(c, name):
    revision = rev(c)
    return {
        "add": {
            "reason": "Preserve the supporting evidence.",
            "expected_revision": revision,
            "description": "Another sheet",
            "files": [upload("another-sheet.txt", LOG + b"z\n")],
        },
        "link": {
            "reason": "Link the supporting records.",
            "expected_revision": revision,
            "system": ExternalSystem.objects.get(key="lis").pk,
            "record_type": "shipment",
            "identifier": "SHP-SYN-000099",
            "display_label": "Pickup 99",
        },
        "unlink": {"expected_revision": revision, "reason": "Wrong action."},
        "withdraw": {"expected_revision": revision, "reason": "Names a patient."},
    }.get(name, {"expected_revision": revision})


@pytest.mark.parametrize("who", AUDIENCES)
@pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
def test_every_evidence_address_for_every_audience(client, world, who, enabled):
    stored = add_files(world)[0]
    row = link_record(world)
    capa_before = rev(world)
    sign_in(client, world, who)
    if not enabled:
        LabModule.objects.update(is_enabled=False)
    readers = {
        "add": ADDERS,
        "link": ADDERS,
        "unlink": ADDERS,
        "download": STAFF,
        "downloads": SUPERVISORS,
        "withdraw": SUPERVISORS,
    }
    wrong = []
    # Reads first, the withdrawal last: a withdrawn file is no longer downloaded by everyone.
    for name in ("add", "link", "unlink", "download", "downloads", "withdraw"):
        url = route_url(world, name, row=row, stored=stored)
        for method in ("get", "post"):
            if not enabled:
                expected = 404
            elif who == "anonymous":
                expected = 302
            elif method == "post" and name in GET_ONLY:
                expected = 405
            elif who not in readers[name]:
                expected = 403
            else:
                expected = 200 if method == "get" else 302
            response = client.get(url) if method == "get" else client.post(url, posted(world, name))
            if response.status_code != expected:
                wrong.append((method, name, expected, response.status_code))
            elif who == "anonymous" and enabled:
                assert response["Location"].startswith(reverse("account_login"))
            elif expected == 302:
                assert response["Location"] == reverse(
                    "nonconformance:capa-detail", args=[world.capa.pk]
                )
    assert not wrong, wrong
    wrote = enabled and who in ADDERS
    assert rev(world) == capa_before + (3 if wrote else 0) + (
        1 if enabled and who in SUPERVISORS else 0
    )
    assert CapaEvidenceFile.objects.count() == (2 if wrote else 1)
    assert (
        fresh(stored).withdrawn_at is not None
        if enabled and who in SUPERVISORS
        else not fresh(stored).withdrawn_at
    )
    assert fresh(row).removed_at is not None if wrote else fresh(row).removed_at is None
    assert CapaEvidenceDownload.objects.count() == (1 if enabled and who in STAFF else 0)


def test_unknown_files_records_and_actions_are_not_found(client, world):
    stored = add_files(world)[0]
    row = link_record(world)
    other = capa_services.raise_capa(
        actor=world.lead, title="Another", problem="Synthetic.", origin="trend", owner=world.agent
    )
    client.force_login(world.lead)
    pk = world.capa.pk
    for name, args in (
        ("capa-evidence-download", [pk, stored.pk + 999]),
        ("capa-evidence-download", [other.pk, stored.pk]),
        ("capa-evidence-withdraw", [pk, stored.pk + 999]),
        ("capa-evidence-withdraw", [other.pk, stored.pk]),
        ("capa-evidence-unlink", [pk, row.pk + 999]),
        ("capa-evidence-unlink", [other.pk, row.pk]),
        ("capa-evidence-add", [pk, world.action.pk + 999]),
        ("capa-evidence-add", [other.pk, world.action.pk]),
        ("capa-evidence-link", [other.pk, world.action.pk]),
        ("capa-evidence-downloads", [pk + 999]),
    ):
        assert client.get(reverse(f"nonconformance:{name}", args=args)).status_code == 404, (
            name,
            args,
        )


# ------------------------------------------------------------------------------ downloads


def test_a_download_sends_the_bytes_with_a_generated_name_and_is_recorded(client, world):
    [stored] = add_files(world)
    client.force_login(world.manager)
    url = route_url(world, "download", stored=stored)
    response = client.get(url)
    assert response.status_code == 200 and response.content == LOG
    number = cur(world).number
    assert response["Content-Disposition"] == (
        f'attachment; filename="{number}-evidence-{stored.pk}.txt"'
    )
    assert NAME not in response["Content-Disposition"]
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "no-store" in response["Cache-Control"]
    again = client.get(url)
    rows = list(CapaEvidenceDownload.objects.order_by("id"))
    assert len(rows) == 2
    assert {row.account_id for row in rows} == {world.manager.pk}
    assert {row.file_id for row in rows} == {stored.pk}
    assert {row.capa_id for row in rows} == {world.capa.pk}
    assert [row.request_ref for row in rows] == [response["X-Request-ID"], again["X-Request-ID"]]


def test_a_withdrawn_file_downloads_for_a_supervisor_only(client, world):
    [stored] = add_files(world)
    withdraw(world, stored)
    url = route_url(world, "download", stored=stored)
    for who in ("agent", "tech", "manager"):
        client.force_login(getattr(world, who))
        assert client.get(url).status_code == 403
    assert not CapaEvidenceDownload.objects.exists()
    for who in ("lead", "admin", "lead2"):
        client.force_login(getattr(world, who))
        response = client.get(url)
        assert response.status_code == 200 and response.content == LOG
    assert CapaEvidenceDownload.objects.count() == 3


@pytest.mark.parametrize("who", ["no_role", "portal"])
def test_accounts_without_a_staff_role_download_nothing(client, world, who):
    [stored] = add_files(world)
    client.force_login(getattr(world, who))
    response = client.get(route_url(world, "download", stored=stored))
    assert response.status_code == 403 and LOG not in response.content
    assert not CapaEvidenceDownload.objects.exists()


def test_a_download_whose_record_cannot_be_written_is_not_sent(client, world, monkeypatch):
    [stored] = add_files(world)
    client.force_login(world.tech)

    def broken(request, record):
        raise DatabaseError("synthetic failure")

    monkeypatch.setattr(access, "keep", broken)
    client.raise_request_exception = False
    response = client.get(route_url(world, "download", stored=stored))
    assert response.status_code >= 500 and LOG not in response.content
    assert not CapaEvidenceDownload.objects.exists()


def test_a_supervisor_reads_who_downloaded_newest_first(client, world):
    first, second = add_files(
        world, files=[log_file(NAME), log_file("second-sheet.txt", LOG + b"x\n")]
    )
    client.force_login(world.tech)
    client.get(route_url(world, "download", stored=first))
    client.force_login(world.agent)
    client.get(route_url(world, "download", stored=second))
    client.force_login(world.lead)
    html = main(client.get(route_url(world, "downloads")))
    assert html.index("second-sheet.txt") < html.index(NAME)
    assert "tech" in html and "agent" in html
    for ref in CapaEvidenceDownload.objects.values_list("request_ref", flat=True):
        assert ref in html


def test_the_downloads_page_is_empty_at_first_and_is_for_supervisors(client, world):
    client.force_login(world.lead)
    assert "No downloads yet" in main(client.get(route_url(world, "downloads")))
    for who in ("agent", "tech", "manager", "no_role", "portal"):
        client.force_login(getattr(world, who))
        assert client.get(route_url(world, "downloads")).status_code == 403


def test_the_downloads_pages_are_drawn_as_of_the_first(client, world):
    [stored] = add_files(world)
    client.force_login(world.tech)
    for _ in range(26):
        client.get(route_url(world, "download", stored=stored))
    client.force_login(world.lead)
    url = route_url(world, "downloads")
    first = main(client.get(url))
    newest = CapaEvidenceDownload.objects.order_by("-id").first()
    assert f"upto={newest.pk}" in first
    oldest = CapaEvidenceDownload.objects.order_by("id").first()
    client.force_login(world.tech)
    client.get(route_url(world, "download", stored=stored))
    client.force_login(world.lead)
    second = main(client.get(url, {"page": 2, "upto": newest.pk}))
    assert oldest.request_ref in second
    assert second.count('class="vr-request-id"') == 1


# ------------------------------------------------------------------------------ the forms


def forms_of(world):
    return {
        "add": (
            "description",
            {
                "description": "Kept description",
                "files": [upload()],
                "reason": "Include the delivery receipt.",
            },
        ),
        "link": (
            "identifier",
            {
                "system": ExternalSystem.objects.get(key="lis").pk,
                "record_type": "shipment",
                "identifier": "SHP-KEPT-1",
                "display_label": "Kept label",
                "reason": "Identify the shipment.",
            },
        ),
        "unlink": ("reason", {"reason": "Kept reason"}),
        "withdraw": ("reason", {"reason": "Kept reason"}),
    }


@pytest.mark.parametrize("name", ["add", "link", "unlink", "withdraw"])
def test_a_form_drawn_from_an_earlier_revision_is_shown_again_with_the_input_kept(
    client, world, name
):
    stored = add_files(world)[0]
    row = link_record(world)
    client.force_login(world.lead)
    url = route_url(world, name, row=row, stored=stored)
    drawn = client.get(url)
    assert drawn.status_code == 200
    revision = rev(world)
    add_files(world, world.tech, description="Another change")  # moves the revision on
    assert rev(world) == revision + 1
    field, values = forms_of(world)[name]
    before = (counts(), row_state(world))
    response = client.post(url, {"expected_revision": revision, **values})
    assert response.status_code == 200
    form = response.context["form"]
    assert capa_services.STALE in form.non_field_errors()
    assert escape(capa_services.STALE) in text(response)
    assert form[field].value() == values[field]
    assert (counts(), row_state(world)) == before


def test_scan_state_controls_evidence_links_without_changing_signed_facts(client, world, settings):
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    clean, held = add_files(world, files=[log_file(), log_file("other.txt", b"other")])
    digest = capa_services.evidence_digest(world.action)
    clean_url = route_url(world, "download", stored=clean)
    held_url = route_url(world, "download", stored=held)
    client.force_login(world.tech)
    args = [world.capa.pk, world.action.pk]
    done = main(client.get(reverse("nonconformance:capa-action-done", args=args)))
    assert (
        "Awaiting scan" in done
        and f'href="{clean_url}"' not in done
        and f'href="{held_url}"' not in done
    )
    assert client.get(clean_url).status_code == 403
    finished(world)
    requests = ScanRequest.objects.filter(source=CapaEvidenceFile._meta.label_lower)
    scanning.complete(requests.get(object_id=clean.pk))
    scanning.complete(requests.get(object_id=held.pk), reason="detected")
    assert capa_services.evidence_digest(world.action) == digest
    page = detail(client, world, "lead")
    form = main(client.get(reverse("nonconformance:capa-action-verify", args=args)))
    for html in page, form:
        assert "Scanned (clean)" in html and f'href="{clean_url}"' in html
        assert "Quarantined" in html and "The scanner detected a threat." in html
        assert "other.txt" in html and f'href="{held_url}"' not in html
    assert client.get(held_url).status_code == 403
    assert client.get(clean_url).content == LOG
    assert CapaEvidenceDownload.objects.get().file_id == clean.pk


def test_the_mark_done_form_shows_the_actions_evidence(client, world):
    [stored] = add_files(world)
    link_record(world)
    client.force_login(world.tech)
    html = main(
        client.get(
            reverse("nonconformance:capa-action-done", args=[world.capa.pk, world.action.pk])
        )
    )
    assert NAME in html and DESCRIPTION in html and LABEL in html
    assert reverse("nonconformance:capa-evidence-download", args=[world.capa.pk, stored.pk]) in html


def test_the_verify_form_shows_the_actions_evidence_withdrawn_files_marked(client, world):
    first, second = add_files(
        world, files=[log_file(NAME), log_file("second-sheet.txt", LOG + b"x\n")]
    )
    link_record(world)
    finished(world)
    withdraw(world, second)
    client.force_login(world.lead)
    html = main(
        client.get(
            reverse("nonconformance:capa-action-verify", args=[world.capa.pk, world.action.pk])
        )
    )
    assert NAME in html and DESCRIPTION in html and LABEL in html and "second-sheet.txt" in html
    assert "Withdrawn" in html
    download = reverse("nonconformance:capa-evidence-download", args=[world.capa.pk, second.pk])
    assert download not in html
    assert reverse("nonconformance:capa-evidence-download", args=[world.capa.pk, first.pk]) in html


def test_a_form_of_an_action_without_evidence_says_so(client, world):
    client.force_login(world.tech)
    html = main(
        client.get(
            reverse("nonconformance:capa-action-done", args=[world.capa.pk, world.action.pk])
        )
    )
    assert "None yet" in html


def test_the_add_form_shows_the_action_and_its_evidence_so_far(client, world):
    add_files(world)
    client.force_login(world.tech)
    page = client.get(route_url(world, "add"))
    html = main(page)
    assert 'enctype="multipart/form-data"' in html
    assert world.action.description in html and NAME in html
    assert "cannot be changed or deleted" in html


def test_the_link_form_offers_no_person_level_type_and_no_role(client, world):
    client.force_login(world.tech)
    html = main(client.get(route_url(world, "link")))
    for person_type in ("patient", "participant", "donor"):
        assert f'value="{person_type}"' not in html
    assert 'value="shipment"' in html and 'name="role"' not in html


def test_the_forms_are_not_offered_where_the_state_does_not_allow_them(client, world):
    finished(world)
    verify(world)
    client.force_login(world.lead)
    for name in ("add", "link"):
        response = client.get(route_url(world, name))
        assert response.status_code == 302
        assert response["Location"] == reverse("nonconformance:capa-detail", args=[world.capa.pk])


def test_the_link_form_is_not_offered_while_no_system_takes_links(client, world, lis):
    ExternalSystem.objects.update(is_active=False)
    client.force_login(world.tech)
    assert client.get(route_url(world, "link")).status_code == 302
    detail = main(client.get(reverse("nonconformance:capa-detail", args=[world.capa.pk])))
    assert "No external system takes new links" in detail
    assert (
        reverse("nonconformance:capa-evidence-link", args=[world.capa.pk, world.action.pk])
        not in detail
    )
    assert "Link a record" in detail  # shown disabled


# ------------------------------------------------------------------------------ the CAPA page


def detail(client, c, who, *, evidence_count=None):
    client.force_login(getattr(c, who))
    response = client.get(reverse("nonconformance:capa-detail", args=[c.capa.pk]))
    if evidence_count is not None:
        assert_counted_panel(response, "evidence-heading", "Evidence", evidence_count)
    return main(response)


def evidence_urls(c, stored, row):
    pk = c.capa.pk
    return {
        "add": reverse("nonconformance:capa-evidence-add", args=[pk, c.action.pk]),
        "link": reverse("nonconformance:capa-evidence-link", args=[pk, c.action.pk]),
        "remove": reverse("nonconformance:capa-evidence-unlink", args=[pk, row.pk]),
        "withdraw": reverse("nonconformance:capa-evidence-withdraw", args=[pk, stored.pk]),
        "download": reverse("nonconformance:capa-evidence-download", args=[pk, stored.pk]),
        "downloads": reverse("nonconformance:capa-evidence-downloads", args=[pk]),
    }


@pytest.mark.parametrize(
    ("who", "add_link", "withdrawing", "who_downloaded"),
    [
        ("lead", True, True, True),
        ("admin", True, True, True),
        ("agent", True, False, False),
        ("tech", True, False, False),
        ("helper", False, False, False),
        ("manager", False, False, False),
    ],
)
def test_the_evidence_panel_offers_each_reader_what_they_may_do(
    client, world, who, add_link, withdrawing, who_downloaded
):
    [stored] = add_files(world)
    row = link_record(world)
    urls = evidence_urls(world, stored, row)
    html = detail(client, world, who, evidence_count=2)
    assert NAME in html and DESCRIPTION in html and LABEL in html and IDENTIFIER in html
    assert f'href="{urls["download"]}"' in html
    assert (f'href="{urls["add"]}"' in html) == add_link
    assert (f'href="{urls["link"]}"' in html) == add_link
    assert (f'href="{urls["remove"]}"' in html) == add_link
    assert (f'href="{urls["withdraw"]}"' in html) == withdrawing
    assert ("Who downloaded its evidence" in html) == who_downloaded
    assert (f'href="{urls["downloads"]}"' in html) == who_downloaded
    assert ("Add files" in html) == add_link and ("Link a record" in html) == add_link


def test_the_evidence_panel_lists_files_and_records_per_action(client, ctx, lis, manager):  # noqa: F811
    opened(ctx, second=True)
    add_files(ctx)
    link_record(ctx)
    add_files(
        ctx,
        ctx.helper,
        action=ctx.second,
        files=[log_file("second-sheet.txt", LOG + b"x\n")],
        description="Second action's sheet",
    )
    link_record(
        ctx, ctx.helper, action=ctx.second, identifier="SHP-SYN-000043", display_label="Pickup 43"
    )
    html = detail(client, ctx, "lead", evidence_count=4)
    first = html[html.index(f'id="evidence-{ctx.action.pk}"') :]
    first = first[: first.index("</tr>")]
    second = html[html.index(f'id="evidence-{ctx.second.pk}"') :]
    second = second[: second.index("</tr>")]
    assert NAME in first and LABEL in first and "second-sheet.txt" not in first
    assert "second-sheet.txt" in second and "Pickup 43" in second and NAME not in second
    assert "Retrain the receiving bench." in first and "Reprint the label template." in second


def test_the_panel_offers_actions_that_could_have_evidence_but_not_planned_ones(client, ctx, lis):  # noqa: F811
    opened(ctx)
    late = add(ctx, actor=ctx.lead, description="A later planned action.")
    html = detail(client, ctx, "lead")
    assert f'id="evidence-{ctx.action.pk}"' in html
    assert f'id="evidence-{late.pk}"' not in html


def test_a_verified_action_is_listed_but_offers_no_adding(client, world):
    [stored] = add_files(world)
    row = link_record(world)
    finished(world)
    verify(world)
    html = detail(client, world, "lead")
    urls = evidence_urls(world, stored, row)
    assert f'id="evidence-{world.action.pk}"' in html and NAME in html
    assert urls["add"] not in html and urls["link"] not in html and urls["remove"] not in html
    assert urls["withdraw"] in html  # a supervisor withdraws whatever the state


def test_a_closed_capa_offers_no_adding_but_a_supervisor_still_withdraws(client, ctx, lis):  # noqa: F811
    closable(ctx)
    close(ctx)
    stored = CapaEvidenceFile.objects.get(action=ctx.action)
    row = CapaEvidenceLink.objects.get(action=ctx.action)
    urls = evidence_urls(ctx, stored, row)
    html = detail(client, ctx, "lead")
    assert NAME in html and LABEL in html
    assert urls["add"] not in html and urls["link"] not in html and urls["remove"] not in html
    assert urls["withdraw"] in html and urls["downloads"] in html
    html = detail(client, ctx, "agent")
    assert urls["withdraw"] not in html and urls["add"] not in html


def test_a_withdrawn_file_is_named_but_linked_for_a_supervisor_only(client, world):
    [stored] = add_files(world)
    row = link_record(world)
    withdraw(world, stored, reason="Shows the wrong bench.")
    urls = evidence_urls(world, stored, row)
    html = detail(client, world, "agent")
    assert NAME in html and "Withdrawn" in html and "Shows the wrong bench." in html
    assert f'href="{urls["download"]}"' not in html and urls["withdraw"] not in html
    html = detail(client, world, "lead")
    assert f'href="{urls["download"]}"' in html and urls["withdraw"] not in html
    assert "Shows the wrong bench." in html


def test_a_removed_record_is_no_longer_listed_but_stays_in_the_database(client, world):
    row = link_record(world)
    unlink(world, row)
    html = detail(client, world, "lead", evidence_count=0)
    assert LABEL not in html
    assert CapaEvidenceLink.objects.filter(pk=row.pk, removed_at__isnull=False).exists()


def test_the_panel_says_none_yet_and_hides_who_downloaded_without_files(client, world):
    html = detail(client, world, "lead", evidence_count=0)
    assert "Who downloaded its evidence" not in html


def test_the_actions_row_counts_its_evidence(client, world):
    add_files(world, files=[log_file(NAME), log_file("second-sheet.txt", LOG + b"x\n")])
    link_record(world)
    html = detail(client, world, "lead")
    assert "Evidence: 2 files, 1 linked record" in html


def test_the_history_names_each_change_and_never_what_it_holds(client, world):
    [stored] = add_files(world)
    row = link_record(world, identifier="SHP-SYN-000043", display_label="Pickup 43")
    unlink(world, row, reason="Wrong record.")
    withdraw(world, stored, reason="Names a patient.")
    client.force_login(world.lead)
    response = client.get(reverse("nonconformance:capa-detail", args=[world.capa.pk]))
    titles = [item["title"] for item in response.context["history"]]
    for expected in ("Evidence file added", "Evidence file withdrawn", "Record linked as evidence"):
        assert expected in titles
    html = main(response)
    history = html[html.index('id="history-heading"') :]
    for secret in (NAME, DESCRIPTION, "Pickup 43", "SHP-SYN-000043"):
        assert secret not in history


# ------------------------------------------------------------------------------ signed closings


def closable(c):
    """Two actions, each with a file and a record, verified; the check made: ready to close."""
    opened(c, second=True)
    add_files(c)
    link_record(c)
    finished(c)
    add_files(
        c,
        c.helper,
        action=c.second,
        files=[log_file("second-sheet.txt", LOG + b"x\n")],
        description="Second action's sheet",
    )
    finished(c, c.second, c.helper)
    link_record(
        c, c.helper, action=c.second, identifier="SHP-SYN-000043", display_label="Pickup 43"
    )
    verify(c, c.action)
    verify(c, c.second)
    status(c, CapaStatus.EFFECTIVENESS_CHECK)
    check(c)
    return c


def signed_record(c, index=-1):
    sign_off = list(signoffs.for_record("nonconformance.capa", c.capa.pk))[index]
    assert signoffs.intact(sign_off)
    return signoffs.signed(sign_off)["record"]


def test_closing_signs_each_actions_evidence(ctx, lis):  # noqa: F811
    closable(ctx)
    withdrawn = CapaEvidenceFile.objects.get(action=ctx.second)
    shown = capa_services.closing_facts(cur(ctx))
    close(ctx)
    record = signed_record(ctx)
    assert record["actions"] == shown["actions"]
    by_id = {item["id"]: item for item in record["actions"]}
    first, second = by_id[ctx.action.pk], by_id[ctx.second.pk]
    stored = CapaEvidenceFile.objects.get(action=ctx.action)
    assert first["evidence"] == {
        "files": [
            {
                "id": stored.pk,
                "description": DESCRIPTION,
                "name": NAME,
                "size": len(LOG),
                "sha256": stored.sha256,
                "withdrawn": False,
            }
        ],
        "records": [
            {
                "system": lis.name,
                "record_type": "Shipment",
                "scheme": "",
                "identifier": IDENTIFIER,
                "label": LABEL,
            }
        ],
    }
    assert second["evidence"]["files"][0]["name"] == "second-sheet.txt"
    assert second["evidence"]["records"][0]["label"] == "Pickup 43"
    assert withdrawn.pk == second["evidence"]["files"][0]["id"]
    assert [closing.intact for closing in capa_selectors.closings(cur(ctx))] == [True]


def test_the_closing_signs_a_withdrawn_flag_and_current_records_only(ctx, lis):  # noqa: F811
    opened(ctx)
    [stored] = add_files(ctx)
    kept = link_record(ctx)
    gone = link_record(ctx, identifier="SHP-SYN-000050", display_label="Removed record")
    unlink(ctx, gone)
    withdraw(ctx, stored)
    finished(ctx)
    verify(ctx)
    status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    check(ctx)
    close(ctx)
    [item] = signed_record(ctx)["actions"]
    assert [file["withdrawn"] for file in item["evidence"]["files"]] == [True]
    assert item["evidence"]["files"][0]["sha256"] == stored.sha256
    assert [record["label"] for record in item["evidence"]["records"]] == [LABEL]
    assert "Removed record" not in str(item) and kept.link.display_label == LABEL


def test_an_action_without_evidence_signs_empty_lists(ctx, lis):  # noqa: F811
    opened(ctx)
    finished(ctx)
    verify(ctx)
    status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    check(ctx)
    close(ctx)
    [item] = signed_record(ctx)["actions"]
    assert item["evidence"] == {"files": [], "records": []}
    assert capa_selectors.closings(cur(ctx))[0].intact


def test_the_closing_page_and_the_stored_closing_show_the_evidence(
    client,
    ctx,
    lis,
    settings,  # noqa: F811
):
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    closable(ctx)
    withdraw(ctx, CapaEvidenceFile.objects.get(action=ctx.second), ctx.lead)
    client.force_login(ctx.lead2)
    url = reverse("nonconformance:capa-close", args=[ctx.capa.pk])
    drawn = client.get(url)
    html = page_of(drawn)
    for expected in (NAME, DESCRIPTION, "second-sheet.txt", LABEL, "Pickup 43", IDENTIFIER):
        assert expected in html
    stored = CapaEvidenceFile.objects.get(action=ctx.action)
    assert stored.sha256 in html and "SHA-256" in html
    assert "withdrawn" in html
    assert "Current scan (outside the signature) · Awaiting scan" in html
    assert drawn.context["facts"] == capa_services.closing_facts(cur(ctx))
    response = client.post(
        url,
        {
            **hidden(drawn),
            "note": NOTE,
            "confirm_username": drawn.wsgi_request.user.username,
            confirmation.PASSWORD_FIELD: PASSWORD,
        },
    )
    assert response.status_code == 302
    queue = ScanRequest.objects.get(source=CapaEvidenceFile._meta.label_lower, object_id=stored.pk)
    scanning.complete(queue, reason="detected")
    assert signed_record(ctx)["actions"] == drawn.context["facts"]["actions"]
    html = page_of(client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk])))
    closing = html[html.index("What was signed") :]
    assert "Current scan (outside the signature) · Quarantined" in closing
    assert "The scanner detected a threat." in closing
    for expected in (NAME, DESCRIPTION, "second-sheet.txt", LABEL, "Pickup 43", stored.sha256):
        assert expected in closing
    assert all(
        row.intact
        for row in client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk])).context[
            "closings"
        ]
    )


def test_changing_evidence_after_the_closing_page_was_drawn_refuses_the_signing_before_the_password(
    client,
    ctx,
    lis,  # noqa: F811
):
    closable(ctx)
    client.force_login(ctx.lead2)
    url = reverse("nonconformance:capa-close", args=[ctx.capa.pk])
    drawn = client.get(url)
    # Nothing is added to a closable CAPA (its actions are verified): a supervisor's withdrawal
    # is the change to its evidence that remains.
    with pytest.raises(ValidationError):
        add_files(ctx, ctx.lead)
    withdraw(ctx, CapaEvidenceFile.objects.get(action=ctx.action), ctx.lead)
    failures = failed_signings()
    refused = client.post(
        url,
        {**hidden(drawn), "note": NOTE, confirmation.PASSWORD_FIELD: "not checked at all"},
    )
    html = page_of(refused)
    assert refused.status_code == 200 and escape(capa_services.STALE) in html
    assert "Not signed" in html and "Incorrect password." not in html
    assert refused.context["form"]["note"].value() == NOTE
    assert failed_signings() == failures and nothing_signed() == (0, 0, 0)
    assert cur(ctx).status != CapaStatus.CLOSED


def craft(c, change, number=1):
    """Store a closing whose sign-off holds the facts as `change` leaves them, with a correct
    checksum: written through the signing service, so only what it holds can be wrong."""
    facts = copy.deepcopy(capa_services.closing_facts(cur(c)))
    change(facts)
    with transaction.atomic():
        sign_off = signoffs.sign(
            signer=c.lead2,
            meaning=SignOffMeaning.APPROVED,
            record_type="nonconformance.capa",
            record_id=c.capa.pk,
            facts={**facts, "closing": {"number": number, "note": NOTE}},
        )
    return CapaClosing.objects.create(capa=cur(c), number=number, sign_off_id=sign_off.pk)


def intact_closings(c):
    return [closing.intact for closing in capa_selectors.closings(cur(c))]


def drop_evidence(facts):
    for item in facts["actions"]:
        del item["evidence"]


def drop_from_second(facts):
    del facts["actions"][1]["evidence"]


def file_without_sha(facts):
    del facts["actions"][0]["evidence"]["files"][0]["sha256"]


def size_as_text(facts):
    facts["actions"][0]["evidence"]["files"][0]["size"] = "12"


def withdrawn_as_text(facts):
    facts["actions"][0]["evidence"]["files"][0]["withdrawn"] = "no"


def evidence_null(facts):
    facts["actions"][0]["evidence"] = None


def evidence_a_list(facts):
    facts["actions"][0]["evidence"] = []


def no_files_key(facts):
    del facts["actions"][0]["evidence"]["files"]


def record_without_label(facts):
    del facts["actions"][0]["evidence"]["records"][0]["label"]


def record_number(facts):
    facts["actions"][0]["evidence"]["records"][0]["identifier"] = 7


def files_not_a_list(facts):
    facts["actions"][0]["evidence"]["files"] = {"id": 1}


def a_null_file(facts):
    facts["actions"][0]["evidence"]["files"] = [None]


def a_negative_size(facts):
    facts["actions"][0]["evidence"]["files"][0]["size"] = -1


def a_boolean_size(facts):
    facts["actions"][0]["evidence"]["files"][0]["size"] = True


def test_a_closing_signed_before_evidence_existed_is_still_intact(client, ctx, lis):  # noqa: F811
    closable(ctx)
    craft(ctx, drop_evidence)
    assert intact_closings(ctx) == [True]
    client.force_login(ctx.lead2)
    response = client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk]))
    assert [closing.intact for closing in response.context["closings"]] == [True]
    html = main(response)
    closing = html[html.index('id="closing-heading"') : html.index('id="history-heading"')]
    assert "Does not match" not in closing and "Signed closing 1" in closing


@pytest.mark.parametrize(
    "change",
    [
        drop_from_second,
        file_without_sha,
        size_as_text,
        withdrawn_as_text,
        evidence_null,
        evidence_a_list,
        no_files_key,
        record_without_label,
        record_number,
        files_not_a_list,
        a_null_file,
        a_negative_size,
        a_boolean_size,
    ],
    ids=lambda change: change.__name__,
)
def test_a_closing_with_evidence_of_the_wrong_shape_or_on_some_actions_only_does_not_match(
    client,
    ctx,
    lis,
    change,  # noqa: F811
):
    closable(ctx)
    craft(ctx, change)
    assert intact_closings(ctx) == [False]
    client.force_login(ctx.lead2)
    baseline_page = page_of(client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk])))
    assert "Does not match" in baseline_page
    # The valid, independently signed verification still shows this file.
    checksum = CapaEvidenceFile.objects.get(action=ctx.action).sha256
    decisions = baseline_page.split('id="decisions-heading"', 1)[1].split(
        'id="approvals-heading"', 1
    )[0]
    assert checksum in decisions and checksum not in baseline_page.replace(decisions, "")


def test_a_good_and_a_bad_closing_are_told_apart_on_the_page(client, ctx, lis):  # noqa: F811
    closable(ctx)
    client.force_login(ctx.lead2)
    baseline = page_of(client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk]))).count(
        "Does not match"
    )
    craft(ctx, drop_evidence, number=1)
    craft(ctx, drop_from_second, number=2)
    craft(ctx, file_without_sha, number=3)
    response = client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk]))
    assert page_of(response).count("Does not match") == baseline + 2
    assert [closing.intact for closing in response.context["closings"]] == [False, False, True]


# ------------------------------------------------------------------------------ holding links


def update_label(c, link, label="A label changed since"):
    link_services.update_link(
        actor=c.lead,
        link_id=link.pk,
        expected_revision=fresh(link).revision,
        display_label=label,
        url=link.url,
        reason="Synthetic correction.",
    )


def test_a_label_edited_between_the_closing_page_and_the_signing_refuses_a_capa_closing(
    client,
    ctx,
    lis,  # noqa: F811
):
    closable(ctx)
    client.force_login(ctx.lead2)
    url = reverse("nonconformance:capa-close", args=[ctx.capa.pk])
    drawn = client.get(url)
    old_digest = drawn.context["form"]["shown_digest"].value()
    revision = rev(ctx)
    update_label(ctx, CapaEvidenceLink.objects.get(action=ctx.action).link)
    assert rev(ctx) == revision  # nothing the revision covers
    assert (
        signing.facts_digest(capa_services.closing_facts(cur(ctx)), fresh(ctx.lead2)) != old_digest
    )
    with pytest.raises(ValidationError) as refused:
        capa_services.close(
            actor=ctx.lead2,
            capa=cur(ctx),
            expected_revision=rev(ctx),
            note=NOTE,
            shown_digest=old_digest,
        )
    assert signing.SIGNED_CHANGED in refused.value.messages
    failures = failed_signings()
    response = client.post(
        url,
        {
            **hidden(drawn),
            "note": NOTE,
            "confirm_username": drawn.wsgi_request.user.username,
            confirmation.PASSWORD_FIELD: PASSWORD,
        },
    )
    html = page_of(response)
    assert response.status_code == 200 and "Not signed" in html
    assert escape(signing.SIGNED_CHANGED) in html and "A label changed since" in html
    assert nothing_signed() == (0, 0, 0) and failed_signings() == failures
    again = client.post(
        url,
        {
            **hidden(response),
            "note": NOTE,
            "confirm_username": drawn.wsgi_request.user.username,
            confirmation.PASSWORD_FIELD: PASSWORD,
        },
    )
    assert again.status_code == 302 and cur(ctx).status == CapaStatus.CLOSED
    assert "A label changed since" in str(signed_record(ctx)["actions"])


@pytest.fixture
def nc_kind(ctx, plain_ticket):  # noqa: F811
    return NcKind(ctx, plain_ticket)


def test_a_label_edited_between_the_closing_page_and_the_signing_refuses_a_nonconformance_closing(
    client, nc_kind
):
    kind = nc_kind
    client.force_login(kind.closer)
    drawn = client.get(kind.url())
    old_digest = drawn.context["form"]["shown_digest"].value()
    assert old_digest == kind.digest(kind.closer)
    update_label(kind.w, kind.external.link)
    assert kind.digest(kind.closer) != old_digest
    with pytest.raises(ValidationError) as refused:
        kind.close(shown_digest=old_digest)
    assert signing.SIGNED_CHANGED in refused.value.messages
    response = client.post(
        kind.url(),
        {
            **hidden(drawn),
            "note": NOTE,
            "confirm_username": drawn.wsgi_request.user.username,
            confirmation.PASSWORD_FIELD: PASSWORD,
        },
    )
    html = page_of(response)
    assert response.status_code == 200 and "Not signed" in html
    assert escape(signing.SIGNED_CHANGED) in html
    assert nothing_signed() == (0, 0, 0) and not kind.is_closed()
    kind.close(shown_digest=kind.digest(kind.closer))
    assert kind.is_closed()


def craft_nc(kind, change):
    """Store a closing of the nonconformance whose sign-off holds its facts as `change` leaves
    them, with a correct checksum (as craft does for a CAPA)."""
    nc = kind.record()
    facts = copy.deepcopy(nc_services.closing_facts(nc))
    change(facts)
    with transaction.atomic():
        sign_off = signoffs.sign(
            signer=kind.closer,
            meaning=SignOffMeaning.APPROVED,
            record_type="nonconformance.nonconformance",
            record_id=nc.pk,
            facts={**facts, "closing": {"number": 1, "note": NOTE}},
        )
    return NonconformanceClosing.objects.create(
        nonconformance=nc, number=1, sign_off_id=sign_off.pk
    )


def nc_closing_intact(kind):
    nc = kind.record()
    [closing] = signing.closings(
        NonconformanceClosing.objects.filter(nonconformance=nc),
        "nonconformance.nonconformance",
        nc.pk,
        "nonconformance",
    )
    return closing.intact


def a_second_record_under_another_scheme(kind):
    """The same order number linked again, under another identifier scheme."""
    nc = kind.record()
    return nc_services.link_record(
        reason="Include the record reviewed.",
        actor=kind.closer,
        nc=nc,
        expected_revision=nc.revision,
        system=kind.external.link.system,
        record_type="order",
        identifier=kind.external.link.identifier,
        identifier_scheme="Shipping desk",
        role="reviewed",
    )


def test_a_nonconformance_closing_signs_each_records_identifier_scheme(nc_kind):
    a_second_record_under_another_scheme(nc_kind)
    records = nc_services.closing_facts(nc_kind.record())["records"]
    assert sorted(item["scheme"] for item in records) == ["", "Shipping desk"]
    assert records[0] != records[1]
    nc_kind.close()
    assert nc_closing_intact(nc_kind)


def drop_every_scheme(facts):
    for item in facts["records"]:
        del item["scheme"]


def drop_one_scheme(facts):
    del facts["records"][-1]["scheme"]


def scheme_a_number(facts):
    facts["records"][0]["scheme"] = 3


@pytest.mark.parametrize(
    ("change", "intact"),
    [(drop_every_scheme, True), (drop_one_scheme, False), (scheme_a_number, False)],
    ids=["signed-before-schemes", "scheme-on-some-records", "scheme-not-text"],
)
def test_a_stored_nonconformance_closing_names_a_scheme_for_every_record_or_none(
    nc_kind, change, intact
):
    a_second_record_under_another_scheme(nc_kind)
    craft_nc(nc_kind, change)
    assert nc_closing_intact(nc_kind) is intact


@pytest.mark.parametrize("digest", ["", "unknown", "A" * 64, "0" * 63], ids=repr)
def test_a_stored_closing_needs_a_sha256_checksum_for_each_file(ctx, lis, digest):  # noqa: F811
    closable(ctx)

    def unreadable(facts):
        facts["actions"][0]["evidence"]["files"][0]["sha256"] = digest

    craft(ctx, unreadable)
    assert intact_closings(ctx) == [False]
    assert signing._shaped({**FILE_FACTS, "sha256": "0" * 64}, signing.FILE)
    assert not signing._shaped({**FILE_FACTS, "sha256": digest}, signing.FILE)


FILE_FACTS = {"id": 1, "description": "Sheet", "name": "sheet.txt", "size": 5, "withdrawn": False}


def test_hold_links_takes_every_record_once_and_none_for_nothing(ctx, lis):  # noqa: F811
    """hold_links takes the records a signature names FOR SHARE (their systems first), ignoring
    repeats and doing nothing for no records. Whether a concurrent edit waits is not exercised
    here; the label tests above show a changed label refuses the signing."""
    closable(ctx)
    ids = list(
        CapaEvidenceLink.objects.filter(action__capa=ctx.capa).values_list("link_id", flat=True)
    )
    signing.hold_links([])
    with transaction.atomic():
        signing.hold_links(ids + ids)
        assert connection.in_atomic_block


# ------------------------------------------------------------------------------ the link page


def link_page(client, who, link):
    client.force_login(who)
    return client.get(reverse("link_records:link-detail", args=[link.pk]))


def test_the_link_page_lists_the_capa_action_that_carries_it_current_and_removed(
    client,
    ctx,
    lis,
    manager,  # noqa: F811
):
    opened(ctx, second=True)
    first = link_record(ctx)
    second = link_record(ctx, ctx.lead, action=ctx.second)
    unlink(ctx, second, ctx.lead, reason="Linked to the wrong action.")
    capa = cur(ctx)
    for who in (ctx.lead, ctx.tech, ctx.agent, manager):
        response = link_page(client, who, first.link)
        assert response.status_code == 200
        html = main(response)
        assert "CAPA evidence" in html
        assert capa.number in html and capa.title in html
        assert ctx.action.description in html and ctx.second.description in html
        assert "Current" in html and "Removed" in html and "Linked to the wrong action." in html
        assert reverse("nonconformance:capa-detail", args=[capa.pk]) in html
        assert [row.pk for row in response.context["capa_evidence"]] == [first.pk, second.pk]


def test_the_link_page_lists_no_capa_evidence_while_the_module_is_off(client, ctx, lis):  # noqa: F811
    opened(ctx)
    row = link_record(ctx)
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    response = link_page(client, ctx.lead, row.link)
    assert response.status_code == 200
    assert list(response.context["capa_evidence"]) == []
    assert "CAPA evidence" not in main(response) and cur(ctx).title not in main(response)


def test_the_link_page_of_a_link_no_capa_carries_has_no_capa_evidence_panel(client, ctx, lis):  # noqa: F811
    opened(ctx)
    link = ExternalRecordLink.objects.create(
        system=lis,
        record_type="shipment",
        identifier="SHP-SYN-ALONE",
        display_label="Alone",
        created_by=ctx.lead,
    )
    response = link_page(client, ctx.lead, link)
    assert response.status_code == 200 and "CAPA evidence" not in main(response)


# ------------------------------------------------------------------------------ the seed


def test_the_seed_gives_the_courier_capas_first_action_a_file_and_a_record(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    capa = Capa.objects.order_by("pk").first()
    action = capa.actions.order_by("pk").first()
    [stored] = CapaEvidenceFile.objects.filter(action=action)
    assert stored.original_name == "courier-pickup-time-note.pdf"
    assert stored.withdrawn_at is None and stored.size == len(bytes(stored.blob.data))
    [row] = CapaEvidenceLink.objects.filter(action=action)
    assert row.removed_at is None
    assert (row.link.identifier, row.link.record_type) == ("SHP-TEST-000117", "shipment")
    assert CapaEvidenceFile.objects.count() == 1 and CapaEvidenceLink.objects.count() == 1
    assert CapaAction.objects.get(pk=action.pk).state == "verified"
    assert AuditEvent.objects.filter(action="capa_action.evidence_added").count() == 1
    assert AuditEvent.objects.filter(action="capa_action.record_linked").count() == 1


def test_a_removal_whose_record_left_reach_is_drawn_as_the_capa_s_form(world, client, monkeypatch):
    """A Remove form whose record the service no longer finds (404 after the page's reading) is
    drawn again with the message, as the CAPA's own form: Cancel back to the CAPA, the typing
    kept, nothing of the record drawn again."""
    row = link_record(world)

    def gone(**kwargs):
        raise Http404("No such linked record.")

    monkeypatch.setattr(capa_services, "unlink_evidence_record", gone)
    client.force_login(world.tech)
    response = client.post(
        reverse("nonconformance:capa-evidence-unlink", args=[world.capa.pk, row.pk]),
        {"expected_revision": rev(world), "reason": "Typed reason."},
    )
    assert response.status_code == 200
    page = response.content.decode()
    capa_url = reverse("nonconformance:capa-detail", args=[world.capa.pk])
    assert f'href="{capa_url}' in page
    assert escape(capa_services.EVIDENCE_GONE) in page
    assert "Typed reason." in page
    assert IDENTIFIER not in main(response)
