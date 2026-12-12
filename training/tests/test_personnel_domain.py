"""Personnel assignments, record integrity and access at the point of change."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier, Event

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.http import Http404

from accounts.acting import close_access
from accounts.models import User
from attachments.inspection import inspect_bytes
from core.models import AuditEvent, LabModule, RecordRevision
from documents.models import DocumentType
from documents.services import laboratory_today
from documents.tests.conftest import grant
from documents.tests.test_concurrency import in_thread, outcome
from documents.tests.test_reading_roles import retire
from documents.tests.test_reviews import in_effect, new_document, upload
from training.personnel import evidence, selectors, services
from training.personnel.models import Credential, CredentialFile, PersonnelFile
from training.selectors import people

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

DAY = date(2024, 2, 29)
FACTS = {
    "kind": "certification",
    "name": "Dispatch coordination",
    "issuer": "Example Desk Training",
    "identifier": "EX-21",
    "issued_on": DAY,
    "valid_until": DAY,
}
COPY = inspect_bytes("copy.txt", b"Administrative training certificate")


def assign(admin, person, supervisor, revision=0):
    return services.set_supervisor(
        actor=admin,
        person=person,
        supervisor=supervisor,
        expected_revision=revision,
        reason="Reporting line changed.",
    )


def add(actor, person, **changes):
    return services.add_credential(actor=actor, person=person, **(FACTS | changes))


def edit(actor, item, **changes):
    return services.update_credential(
        actor=actor,
        credential=item,
        expected_revision=item.revision,
        **(FACTS | {"issuer": "Example Dispatch School", "reason": "Issuer correction."} | changes),
    )


def test_only_admin_assigns_and_current_supervisor_manages(admin, tech, lead, make_user, portal):
    other = make_user("other", "supervisor")
    item = add(admin, tech)
    assert selectors.personnel_file(tech) is None
    assert selectors.visible_credentials(tech, tech.pk).get() == item
    assert not PersonnelFile.objects.exists()
    for actor in (lead, other, portal, tech):
        with pytest.raises(PermissionDenied):
            assign(actor, tech, lead)
        with pytest.raises(PermissionDenied):
            edit(actor, item)
        if actor != tech:
            with pytest.raises(PermissionDenied):
                selectors.visible_credentials(actor, tech.pk)
    for invalid in (tech, portal, make_user("former", "supervisor", is_active=False)):
        with pytest.raises(ValidationError):
            assign(admin, tech, invalid)
    with pytest.raises(ValidationError):
        assign(admin, lead, lead)
    assigned = assign(admin, tech, lead)
    assert assigned.supervisor == lead and assigned.created_by == admin
    assert selectors.can_manage(lead, tech) and not selectors.can_admin(lead)
    assert selectors.can_admin(admin) and not selectors.can_manage(tech, tech)
    assert selectors.scoped_credentials(lead).get() == item
    old = selectors.visible_credentials(lead, tech.pk)
    due = selectors.scoped_credentials(lead)
    with pytest.raises(ValidationError, match="changed"):
        assign(admin, tech, other)
    changed = assign(admin, tech, other, assigned.revision)
    assert list(old) == list(due) == []
    assert not selectors.can_view(lead, tech)
    with pytest.raises(PermissionDenied):
        edit(lead, item)
    assert edit(other, item).revision == 2
    cleared = assign(admin, tech, None, changed.revision)
    assert cleared.supervisor is None and not selectors.can_view(other, tech)


def test_no_access_from_stale_users_or_module_readings(admin, tech, lead, module_on, make_user):
    assign(admin, tech, lead)
    item = add(lead, tech)
    former = make_user("former", "admin", is_active=False)
    machine = User.objects.create_user("machine", is_machine=True, is_active=False)
    for actor in (machine, former):
        assert not selectors.can_admin(actor)
        assert not selectors.can_view(actor, tech)
        with pytest.raises(PermissionDenied):
            edit(actor, item)
        with pytest.raises(ValidationError):
            add(admin, actor)
    due = selectors.scoped_credentials(lead)
    lead.groups.clear()
    assert not selectors.can_view(lead, tech) and list(due) == []
    with pytest.raises(PermissionDenied):
        edit(lead, item)
    due = selectors.scoped_credentials(admin)
    module_on.is_enabled = False
    module_on.save()
    assert not selectors.can_view(admin, tech) and list(due) == []
    with pytest.raises(Http404):
        selectors.visible_credentials(tech, tech.pk)
    with pytest.raises(Http404):
        edit(admin, item)


def test_former_staff_history_stays_scoped_and_out_of_due(admin, tech, lead, make_user):
    other = make_user("other", "supervisor")
    item = add(admin, tech)
    assign(admin, tech, lead)
    tech.is_active = False
    tech.save(update_fields=["is_active"])
    assert not people(other).filter(pk=tech.pk).exists()
    for actor in (lead, admin):
        assert people(actor).filter(pk=tech.pk).exists()
        assert selectors.visible_credentials(actor, tech.pk).get() == item
        assert not selectors.scoped_credentials(actor).exists()
        with pytest.raises(ValidationError):
            add(actor, tech)
        with pytest.raises(ValidationError):
            edit(actor, item)
    services.withdraw_credential(
        actor=lead, credential=item, expected_revision=1, reason="Superseded."
    )
    assign(admin, tech, None, 1)
    assert not people(lead).filter(pk=tech.pk).exists()
    assert people(admin).filter(pk=tech.pk).exists()


def test_credentials_keep_exact_dates_and_number_through_withdrawal(admin, tech):
    for invalid in (
        {"kind": "invalid"},
        {"name": " "},
        {"issuer": "x" * 161},
        {"identifier": "x" * 101},
        {"issued_on": None},
        {"valid_until": DAY - timedelta(days=1)},
    ):
        with pytest.raises(ValidationError):
            add(admin, tech, **invalid)
    item = add(admin, tech, name=" Dispatch coordination ", files=[COPY])
    assert item.name == FACTS["name"] and item.valid_until == item.issued_on == DAY
    assert item.number == f"CRD-{item.pk:06d}" and item.identifier == FACTS["identifier"]
    for change in ({"reason": " "}, {"issuer": item.issuer}):
        with pytest.raises(ValidationError):
            edit(admin, item, **change)
    updated = edit(admin, item, valid_until=None, identifier="")
    assert updated.evidence_id == item.evidence_id and updated.valid_until is None
    with pytest.raises(ValidationError, match="changed"):
        edit(admin, item)
    with pytest.raises(ValidationError):
        services.withdraw_credential(
            actor=admin, credential=updated, expected_revision=2, reason=" "
        )
    withdrawn = services.withdraw_credential(
        actor=admin, credential=updated, expected_revision=2, reason=" Superseded. "
    )
    assert withdrawn.withdrawn_by == admin and withdrawn.withdrawal_reason == "Superseded."
    assert withdrawn.number == item.number and withdrawn.evidence_id == item.evidence_id
    with pytest.raises(ValidationError, match="withdrawn"):
        edit(admin, withdrawn)
    assert list(
        RecordRevision.objects.filter(family="personnel_credential")
        .order_by("number")
        .values_list("reason", flat=True)
    ) == ["", "Issuer correction.", "Superseded."]
    assert AuditEvent.objects.filter(object_type="training.credential", reason="").count() == 3


def test_position_uses_active_staff_documents_and_current_read_scope(
    admin, lead, tech, version, team, pdf, make_user
):
    def set_position(value, revision):
        return services.set_position(
            actor=lead,
            person=tech,
            expected_revision=revision,
            version=value,
            reason="New assignment.",
        )

    assign(admin, tech, lead)
    instruction = new_document(lead, team, "DOC-102", DocumentType.CLIENT_INSTRUCTION)
    approver = grant(make_user("approver", "technical"), "approve_client_instructions")
    public = in_effect(lead, approver, instruction, pdf, day=laboratory_today())
    draft = upload(lead, new_document(lead, team, "DOC-103"), pdf)
    assert selectors.versions(lead, tech).get() == version
    for invalid in (draft, public):
        with pytest.raises(ValidationError, match="currently in effect"):
            set_position(invalid, 1)
    record = set_position(version, 1)
    assert selectors.readable_position(tech, record.position_version_id) == version
    with pytest.raises(ValidationError, match="changed"):
        assign(admin, tech, None, 1)
    retire(lead, version.document, laboratory_today(), days=0)
    assert selectors.readable_position(tech, version.pk) is None
    assert selectors.readable_position(lead, version.pk) == version
    with pytest.raises(ValidationError, match="currently in effect"):
        set_position(version, 2)
    assert set_position(None, 2).position_version_id is None
    stale = selectors.readable_positions(lead)
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    assert not stale.exists()
    assert not selectors.versions(lead, tech).exists()
    assert selectors.readable_position(lead, version.pk) is None
    with pytest.raises(Http404):
        set_position(version, 3)


def test_database_preserves_identity_file_ownership_and_revisions(admin, tech, lead):
    assign(admin, tech, lead)
    first = add(admin, tech, files=[COPY])
    other = add(admin, lead)
    with pytest.raises(DatabaseError, match="Evidence must belong"), transaction.atomic():
        Credential.objects.filter(pk=other.pk).update(evidence_id=first.evidence_id, revision=2)
    for model in (PersonnelFile, Credential, CredentialFile):
        with pytest.raises(DatabaseError), transaction.atomic():
            model.objects.update(id=123456)
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM {connection.ops.quote_name(model._meta.db_table)}")
    with pytest.raises(DatabaseError, match="Missing personnel history"), transaction.atomic():
        Credential.objects.filter(pk=other.pk).update(issuer="Change without audit", revision=2)
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS training_credential_revision IMMEDIATE")
    services.withdraw_credential(
        actor=lead, credential=first, expected_revision=1, reason="Retired."
    )
    with pytest.raises(DatabaseError, match="withdrawn"), transaction.atomic():
        Credential.objects.filter(pk=first.pk).update(name="Late correction", revision=3)


@pytest.mark.django_db(transaction=True)
def test_only_one_first_assignment_commits(admin, tech, lead, make_user):
    start = Barrier(2)

    def assign_once(supervisor):
        start.wait(timeout=10)
        return assign(admin, tech, supervisor)

    other = make_user("other", "supervisor")
    with ThreadPoolExecutor(2) as pool:
        futures = [
            pool.submit(in_thread(lambda who=who: assign_once(who))) for who in (other, lead)
        ]
        results = [outcome(future) for future in futures]
    assert sum(isinstance(result, ValidationError) for result in results) == 1, results
    assert PersonnelFile.objects.get().revision == 1
    assert RecordRevision.objects.get(family="personnel_file").number == 1


@pytest.mark.django_db(transaction=True)
def test_competing_replacements_keep_only_the_committed_upload(admin, tech, lead):
    assign(admin, tech, lead)
    item = add(admin, tech, files=[COPY])
    start = Barrier(2)

    def replace(actor):
        new_copy = inspect_bytes("new.txt", f"Replacement from {actor.username}".encode())
        start.wait(timeout=10)
        return edit(actor, item, files=[new_copy])

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(in_thread(lambda who=who: replace(who))) for who in (lead, admin)]
        results = [outcome(future) for future in futures]
    assert sum(isinstance(result, ValidationError) for result in results) == 1, results
    current = Credential.objects.get()
    assert current.revision == 2 and current.evidence_id != item.evidence_id
    assert current.files.count() == 2
    assert (
        current.evidence.uploaded_by
        == AuditEvent.objects.get(action="training.credential_updated").actor
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["replace", "download"])
def test_assignment_loss_refuses_waiting_evidence_change_or_read(
    admin, tech, lead, monkeypatch, operation
):
    assign(admin, tech, lead)
    item = add(lead, tech, files=[COPY])
    entered = Event()
    lock = services.lock_enabled

    def entering(module):
        entered.set()
        return lock(module)

    def work():
        if operation == "replace":
            return edit(lead, item, files=[inspect_bytes("new.txt", b"Replacement")])
        return evidence.download(
            actor=lead, person_id=tech.pk, credential_id=item.pk, file_id=item.evidence_id
        )

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assign(admin, tech, None, 1)
            monkeypatch.setattr(services, "lock_enabled", entering)
            future = pool.submit(in_thread(work))
            assert entered.wait(timeout=10)
        result = outcome(future)
    assert isinstance(result, PermissionDenied), result
    assert CredentialFile.objects.get().pk == item.evidence_id
    assert Credential.objects.get().revision == 1
    assert not AuditEvent.objects.filter(action="training.credential_file_downloaded").exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("role", ["supervisor", "staff"])
def test_writes_wait_for_account_access_and_recheck_roles(admin, tech, lead, role, monkeypatch):
    assign(admin, tech, lead)
    account = lead if role == "supervisor" else tech
    entered = Event()
    share = services.share_access

    def entering(ids):
        entered.set()
        return share(ids)

    monkeypatch.setattr(services, "share_access", entering)
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            close_access([account.pk])
            account.groups.clear()
            future = pool.submit(in_thread(lambda: add(lead, tech)))
            assert entered.wait(timeout=10)
        result = outcome(future)
    assert isinstance(result, PermissionDenied if role == "supervisor" else ValidationError)
    assert not Credential.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_migration_cannot_discard_personnel_history(admin, tech):
    item = add(admin, tech)
    # Keep later training migrations installed when reversal reaches this guard.
    with pytest.raises(DatabaseError, match="Cannot reverse training 0003"), transaction.atomic():
        MigrationExecutor(connection).migrate([("training", "0002_competence")])
    assert Credential.objects.get() == item
