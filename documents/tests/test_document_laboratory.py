"""Laboratory selection never changes who can see a document or who can approve it."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from core import history, signoffs
from core.models import AuditEvent, LabContact
from documents import reading, services
from documents.models import Document
from locations.models import PerformingLaboratory
from locations.quality import WHOLE

from .test_concurrency import in_thread
from .test_flow import approved, fresh, new_document, upload
from .test_master_list import listed, rows_of
from .test_reviews import review, schedule, submit

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


@pytest.fixture
def laboratory():
    return PerformingLaboratory.objects.create(name="West office", code="WEST")


def create(lead, team, laboratory, number="DOC-1"):
    return services.create_document(
        actor=lead,
        number=number,
        title="Example schedule",
        doc_type="policy",
        owner_team=team,
        laboratory=laboratory,
    )


def edit(lead, document, **changes):
    return services.edit_document(
        actor=lead,
        document=document,
        owner_team=document.owner_team,
        title=changes.pop("title", document.title),
        expected_revision=document.revision,
        reason="Update the schedule.",
        **changes,
    )


def test_create_edit_and_history_freeze_the_original_name(client, lead, team, laboratory):
    client.force_login(lead)
    url = reverse("documents:create")
    assert client.get(url).context["form"].fields["laboratory"].empty_label == WHOLE
    created = client.post(
        url,
        {
            "number": "DOC-2",
            "title": "Example document",
            "owner_team": team.pk,
            "doc_type": "procedure",
            "laboratory": laboratory.pk,
        },
    )
    assert created.status_code == 302
    document = Document.objects.get(number="DOC-2")
    assert document.laboratory == laboratory
    assert laboratory.name in client.get(created.url).content.decode()
    original = laboratory.name
    laboratory.name = "West annex"
    laboratory.is_active = False
    laboratory.save()
    url = reverse("documents:edit", args=[document.pk])
    field = client.get(url).context["form"]["laboratory"]
    assert field.value() == laboratory.pk and "(inactive)" in str(field)
    changed, _ = edit(lead, document, title="Example update")
    assert changed.laboratory_id == laboratory.pk
    saved = client.post(
        url,
        {
            "title": changed.title,
            "expected_revision": changed.revision,
            "owner_team": team.pk,
            "laboratory": "",
            "reason": "Applies everywhere.",
        },
    )
    assert saved.status_code == 302 and fresh(document).laboratory_id is None
    event = AuditEvent.objects.get(
        action="document.edited", object_id=str(document.pk), after__laboratory=None
    )
    assert event.before["laboratory"] == laboratory.pk and event.after["laboratory"] is None
    assert event.reason == "Applies everywhere."
    record = history.read_history(lead, "document", document.pk)
    assert not record.incomplete
    before, after = (
        next(c.after for c in record.entries[index].changes if c.field == "Performing laboratory")
        for index in (0, 2)
    )
    assert original in before and after == WHOLE
    assert not any(c.field == "Performing laboratory" for c in record.entries[1].changes)
    with pytest.raises(ValidationError, match="active performing laboratory"):
        edit(lead, fresh(document), laboratory=laboratory)


def test_master_filter_sort_export_and_staff_access(client, tech, lead, team, laboratory):
    first = create(lead, team, laboratory)
    shared = new_document(lead, team)
    east = PerformingLaboratory.objects.create(name="=East", code="EAST")
    second = create(lead, team, east, "DOC-3")
    third = create(lead, team, laboratory, "DOC-0")
    laboratory.is_active = False
    laboratory.save()
    client.force_login(tech)
    assert listed(client, laboratory="organization") == [shared.number]
    assert listed(client, sort="laboratory") == [
        second.number,
        first.number,
        third.number,
        shared.number,
    ]
    assert listed(client, sort="-laboratory") == [
        shared.number,
        first.number,
        third.number,
        second.number,
    ]
    assert listed(client, laboratory=laboratory.pk, q="DOC-1") == [first.number]
    page = client.get(reverse("documents:list"), {"laboratory": east.pk, "doc_type": "policy"})
    assert "Performing laboratory" in page.content.decode()
    (row,) = rows_of(client.get(page.context["export_url"]))
    assert row["Number"] == second.number and row["Performing laboratory"] == "'=East"
    invalid = client.get(reverse("documents:master-list"), {"laboratory": "bogus"})
    assert invalid.status_code == 302 and "laboratory=bogus" in invalid.url
    assert client.get(reverse("documents:detail", args=[first.pk])).status_code == 200
    assert client.get(reverse("documents:edit", args=[first.pk])).status_code == 403


def test_decisions_fix_the_laboratory_and_use_its_director(
    client, lead, team, laboratory, policy_approver, pdf
):
    document = create(lead, team, laboratory)
    LabContact.objects.create(laboratory=laboratory, kind="director", name="Example West")
    version = approved(lead, policy_approver, document, pdf)
    schedule(lead, document, version, services.laboratory_today())
    signed_review = review(policy_approver, document, version)
    for signature in (version.approval, signed_review.sign_off):
        assert signoffs.signed(signature)["record"]["document"]["laboratory_id"] == laboratory.pk
    laboratory.name = "Renamed office"
    laboratory.save()
    client.force_login(lead)
    detail = client.get(reverse("documents:detail", args=[document.pk]))
    assert "Example West" in detail.content.decode()
    assert detail.context["current_sign_off"].is_intact
    assert services.review_intact(fresh(signed_review))
    url = reverse("documents:edit", args=[document.pk])
    form = client.get(url).context["form"]
    assert form.fields["laboratory"].disabled
    refused = client.post(
        url,
        {
            "expected_revision": fresh(document).revision,
            "title": "Attempt to change a signed scope",
            "owner_team": team.pk,
            "laboratory": "",
            "reason": "Applies everywhere.",
        },
    )
    assert "laboratory" in refused.context["form"].errors
    assert fresh(document).title == document.title
    with pytest.raises(ValidationError, match="after a signed approval"):
        edit(lead, fresh(document), laboratory=None)
    with pytest.raises(DatabaseError, match="fixed"), transaction.atomic():
        Document.objects.filter(pk=document.pk).update(laboratory=None)
    assert services.decision_intact(fresh(version), fresh(version.approval))


def test_remove_active_assignments_before_changing_laboratory(lead, team, laboratory):
    document = new_document(lead, team)
    assignment, _ = reading.assign(
        actor=lead, document=document, team=team, expected_revision=1, reason="Read the schedule."
    )
    with pytest.raises(ValidationError, match="Remove the reading assignments"):
        edit(lead, fresh(document), laboratory=laboratory)
    reading.remove_assignment(
        actor=lead,
        document=document,
        assignment_id=assignment.pk,
        expected_revision=2,
        reason="Replace this assignment.",
    )
    updated, changed = edit(lead, fresh(document), laboratory=laboratory)
    assert changed and updated.laboratory_id == laboratory.pk


def test_reassignment_invalidates_open_signing_and_a_signed_return_fixes_it(
    lead, team, laboratory, director, pdf
):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    document = fresh(document)
    shown = services.digest_shown(services.signed_facts(document, version), director)
    updated, _ = edit(lead, document, laboratory=laboratory)
    decision = {
        "actor": director,
        "document": updated,
        "version_id": version.pk,
        "expected_revision": updated.revision,
        "reason": "Please update the example schedule.",
    }
    with pytest.raises(ValidationError, match="What this page shows changed"):
        services.return_version(**decision, shown_digest=shown)
    returned = services.return_version(**decision)
    assert services.decision_intact(returned, returned.rejection)
    with pytest.raises(ValidationError, match="signed approval or return"):
        edit(lead, fresh(document), laboratory=None)


def test_retirement_fixes_the_laboratory(lead, team, laboratory):
    document = create(lead, team, laboratory)
    services.retire_document(
        actor=lead,
        document=document,
        retired_on=services.laboratory_today(),
        expected_revision=document.revision,
        reason="Withdraw the schedule.",
    )
    with pytest.raises(ValidationError, match="retirement"):
        edit(lead, fresh(document), laboratory=None)


@pytest.mark.django_db(transaction=True)
def test_concurrent_lab_change_rechecks_selection_under_lock(lead, team, laboratory):
    document = new_document(lead, team)
    with ThreadPoolExecutor(1) as pool, transaction.atomic():
        PerformingLaboratory.objects.filter(pk=laboratory.pk).update(is_active=False)
        change = pool.submit(in_thread(lambda: edit(lead, document, laboratory=laboratory)))
        with pytest.raises(ValidationError, match="editing this laboratory"):
            change.result(timeout=10)
    assert fresh(document).revision == 1
    assert not AuditEvent.objects.filter(action="document.edited").exists()


@pytest.mark.django_db(transaction=True)
def test_downgrade_does_not_discard_scoped_documents(lead, team, laboratory):
    document = create(lead, team, laboratory)
    try:
        with pytest.raises(DatabaseError, match="0007 cannot be reversed"):
            MigrationExecutor(connection).migrate([("documents", "0006_signed_returns")])
        assert fresh(document).laboratory_id == laboratory.pk
    finally:
        # Dependent migrations, including the request catalog, reverse before the guard runs.
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
