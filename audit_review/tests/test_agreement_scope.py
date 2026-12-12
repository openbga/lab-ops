"""A workspace reading follows current agreement and onboarding access."""

import pytest
from django.urls import reverse

from agreements import evidence, services, suppliers
from agreements.models import Kind, Outcome
from attachments.inspection import inspect_bytes
from audit_review.models import Source
from audit_review.sources import PAGE_SIZE, ReviewScope, describe, records_for
from checklists.onboarding import services as onboarding
from checklists.onboarding.models import Purpose
from core.models import LabModule
from documents.services import laboratory_today
from region_access.models import RegionGrant, RegionPolicy

from .conftest import review_permission
from .test_workspace import REASON_TEXT, SNAPSHOT_TEXT, event, rows_of, url

pytestmark = pytest.mark.django_db

DOWNLOAD = "agreements.file_downloaded"
SUPPLIER = "agreements.supplier_created"
STARTED = "checklists.onboarding_started"
EXPORT = "record_history.exported"


@pytest.fixture
def admin(make_user):
    user = make_user("administrator", "admin")
    user.user_permissions.add(review_permission())
    return user


@pytest.fixture
def assigned(make_user):
    user = make_user("assigned", "technical")
    user.user_permissions.add(review_permission())
    return user


@pytest.fixture
def agreement(admin, clinic, assigned):
    LabModule.objects.create(key="agreements", is_enabled=True, revision=1)
    return services.create(
        actor=admin,
        client=clinic,
        expected_revision=clinic.revision,
        title="Client contact agreement",
        starts_on=laboratory_today(),
        reviewer=assigned,
        review_due_on=laboratory_today(),
        files=[inspect_bytes("contacts.txt", b"Private contact details")],
    )


def changes(reader):
    return records_for(Source.CHANGES, ReviewScope(reader) if reader else None)


def test_a_page_of_download_events_reads_organization_names_in_bulk(
    assigned, agreement, clinic, django_assert_num_queries
):
    item = agreement.files.get()
    for _ in range(PAGE_SIZE):
        event(assigned, item, action=DOWNLOAD)
    scope = ReviewScope(assigned)
    downloads = scope.changes().filter(action=DOWNLOAD)
    # Matching events, their actors and the organizations of the files.
    with django_assert_num_queries(3):
        rows = describe(Source.CHANGES, downloads, scope)
    assert len(rows) == PAGE_SIZE
    assert all(row.cells[1].note == clinic.name for row in rows)


def test_supplier_and_client_events_follow_each_party_even_for_shared_actions(
    admin, reviewer, agent, agreement, assigned, clinic, client
):
    supplier = suppliers.create(
        actor=admin, name="Example Dispatch Partners", kind=Kind.SERVICE, service="Courier service"
    )
    terms = services.create(
        actor=admin,
        supplier=supplier,
        expected_revision=supplier.revision,
        title="Courier service terms",
        starts_on=laboratory_today(),
        files=[inspect_bytes("terms.txt", b"Private courier terms")],
    )
    client.force_login(admin)
    for family, record in (("supplier", supplier), ("agreement", terms), ("agreement", agreement)):
        assert (
            client.post(reverse("record_history:csv", args=[family, record.pk])).status_code == 200
        )
    for record in (terms, agreement):
        evidence.download(actor=admin, agreement_id=record.pk, file_id=record.files.get().pk)
    public = event(admin, clinic, action=EXPORT)
    assert changes(None).get() == public
    assert changes(admin).count() == 9
    assert changes(reviewer).count() == 6
    assert (
        not changes(reviewer)
        .filter(object_type="agreements.agreement", object_id=agreement.pk)
        .exists()
    )
    for reader in (assigned, agent):
        assert changes(reader).count() == 4
        assert changes(reader).get(action=DOWNLOAD).object_id == str(agreement.files.get().pk)
        assert not changes(reader).filter(action=SUPPLIER).exists()
    assert client.get(url("changes", organization=clinic.pk)).context["total"] == 4

    for action in (SUPPLIER, DOWNLOAD):
        assert client.get(url("changes", action=action)).context["total"]
    private = {"filters__action__in": (SUPPLIER, DOWNLOAD)}
    assert not records_for(Source.USES, None).filter(**private).exists()
    assert ReviewScope(reviewer).uses().filter(**private).get().filters["action"] == SUPPLIER
    assert not ReviewScope(agent).uses().filter(**private).exists()
    held = changes(admin)
    uses = ReviewScope(admin).uses().filter(**private)
    assert uses.count() == 2
    RegionPolicy.objects.create(is_enabled=True)
    assert not held.exclude(pk=public.pk).exists() and not uses.exists()
    RegionGrant.objects.create(user=admin, granted_by=admin)
    assert held.count() == 9 and uses.count() == 2
    LabModule.objects.filter(key="agreements").update(is_enabled=False)
    assert held.get() == public and not uses.exists()


def test_reassignment_removes_old_files_reviews_counts_choices_and_saved_exports(
    client, admin, assigned, agreement, reviewer, clinic
):
    agreement = services.review(
        actor=assigned,
        agreement=agreement,
        expected_revision=agreement.revision,
        reviewed_on=laboratory_today(),
        outcome=Outcome.ACCEPTED,
        note="Private review notes",
    )
    review = agreement.reviews.get()
    event(admin, review, action=EXPORT)
    details = dict(
        actor=admin,
        title=agreement.title,
        starts_on=agreement.starts_on,
        review_due_on=laboratory_today(),
        reason=REASON_TEXT,
    )
    agreement = services.edit(
        **details,
        agreement=agreement,
        expected_revision=agreement.revision,
        reviewer=assigned,
        files=[inspect_bytes("new.txt", b"Private replacement")],
    )
    evidence.download(actor=assigned, agreement_id=agreement.pk, file_id=review.file_id)
    client.force_login(assigned)
    page = client.get(url("changes", organization=clinic.pk))
    assert page.context["total"] == 5
    assert DOWNLOAD in dict(page.context["filter_form"].fields["action"].choices)
    assert client.get(url("people")).context["summary"].totals["changes"] == 5
    export = page.context["export_url"]
    body = client.get(export).content.decode()
    assert "Agreement file" in body and body.count(clinic.name) == 5
    for hidden in (agreement.title, review.note, "contacts.txt", REASON_TEXT, SNAPSHOT_TEXT):
        assert hidden not in body
    uses = rows_of(client.get(url("uses")))
    assert uses and all(row.cells[2].missing for row in uses)

    held = changes(assigned)
    services.edit(
        **details, agreement=agreement, expected_revision=agreement.revision, reviewer=reviewer
    )
    assert not held.exists()
    assert changes(reviewer).count() == 6
    assert clinic.name.encode() not in client.get(export).content
    page = client.get(url("changes"))
    assert page.context["total"] == 0
    assert DOWNLOAD not in dict(page.context["filter_form"].fields["action"].choices)
    assert client.get(url("people")).context["summary"].totals["changes"] == 0


def test_onboarding_history_follows_the_last_assignment_and_checklists_switch(
    client, admin, agent, assigned, reviewer, clinic
):
    LabModule.objects.create(key="checklists", is_enabled=True, revision=1)
    run = onboarding.start(
        actor=admin,
        client=clinic,
        expected_revision=clinic.revision,
        title="Set up contacts",
        purpose=Purpose.SETUP,
        labels=["Confirm contact hours"],
        assignee=assigned,
        due_on=laboratory_today(),
    )
    event(admin, run, action=EXPORT)
    step = run.steps.get()
    event(admin, step, action=EXPORT)
    client.force_login(assigned)
    page = client.get(url("changes", organization=clinic.pk))
    assert page.context["total"] == 3
    assert client.get(url("changes", action=STARTED)).context["total"] == 1
    assert not changes(None).exists() and not changes(reviewer).exists()
    assert not ReviewScope(assigned).uses().filter(filters__action=STARTED).exists()
    uses = ReviewScope(agent).uses().filter(filters__action=STARTED)
    assert uses.exists()
    held = changes(assigned)
    onboarding.assign(
        actor=admin,
        run=run,
        expected_revision=run.revision,
        step=step,
        assignee=reviewer,
        due_on=step.due_on,
        reason=REASON_TEXT,
    )
    assert not held.exists()
    assert clinic.name.encode() not in client.get(page.context["export_url"]).content
    assert changes(reviewer).count() == changes(agent).count() == 4
    LabModule.objects.filter(key="checklists").update(is_enabled=False)
    assert not changes(admin).exists() and not uses.exists()
