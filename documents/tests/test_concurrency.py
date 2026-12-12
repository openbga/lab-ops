"""Controlled documents under concurrent changes: two approvals of one version sign once; an
approval and a withdrawal of one version make one change; two documents whose numbers differ only
in letter case make one; an approval waits for, and is refused after, the removal of the approver's
capability. Synthetic data only."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from accounts.acting import close_access
from core.models import SignOff
from documents import services
from documents.models import Document, Version

from .conftest import grant


def in_thread(work):
    def run():
        try:
            return work()
        finally:
            connection.close()

    return run


def outcome(future):
    try:
        return future.result(timeout=30)
    except Exception as error:  # noqa: BLE001 - the test inspects which refusal it was
        return error


def fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


@pytest.fixture
def in_review(module_on, lead, team, pdf):
    document = services.create_document(
        actor=lead,
        number="SOP-CHEM-012",
        title="Glucose assay",
        doc_type="procedure",
        owner_team=team,
    )
    version = services.add_version(
        actor=lead,
        document=document,
        label="1",
        change_summary="First issue.",
        upload=pdf,
        expected_revision=document.revision,
    )
    document = fresh(document)
    services.submit_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="The draft is ready for approval.",
    )
    return fresh(document), fresh(version)


@pytest.mark.django_db(transaction=True)
def test_two_approvals_at_once_sign_once(in_review, director, make_user):
    other = grant(make_user("approver2", "technical"), "approve_procedures")
    document, version = in_review
    barrier = threading.Barrier(2)

    def approve(account):
        def work():
            barrier.wait(timeout=10)
            return services.approve_version(
                actor=account,
                document=document,
                version_id=version.pk,
                expected_revision=document.revision,
                reason="Checked the draft and its file.",
            )

        return work

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(in_thread(approve(account))) for account in (director, other)]
        results = [outcome(future) for future in futures]
    approved = [r for r in results if isinstance(r, Version)]
    refused = [r for r in results if isinstance(r, ValidationError)]
    assert len(approved) == 1 and len(refused) == 1, results
    assert SignOff.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_an_approval_and_a_withdrawal_at_once_make_one_change(in_review, director, lead):
    document, version = in_review
    barrier = threading.Barrier(2)

    def approve():
        barrier.wait(timeout=10)
        return services.approve_version(
            actor=director,
            document=document,
            version_id=version.pk,
            expected_revision=document.revision,
            reason="Checked the draft and its file.",
        )

    def withdraw():
        barrier.wait(timeout=10)
        return services.withdraw_version(
            actor=lead,
            document=document,
            version_id=version.pk,
            reason="Wrong file.",
            expected_revision=document.revision,
        )

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(in_thread(approve)), pool.submit(in_thread(withdraw))]
        results = [outcome(future) for future in futures]
    assert sum(isinstance(r, Version) for r in results) == 1, results
    assert sum(isinstance(r, ValidationError) for r in results) == 1, results
    state = fresh(version).state
    assert state in ("approved", "withdrawn")
    assert SignOff.objects.count() == (1 if state == "approved" else 0)


@pytest.mark.django_db(transaction=True)
def test_numbers_differing_only_in_case_at_once_make_one_document(module_on, lead, team):
    barrier = threading.Barrier(2)

    def create(number):
        def work():
            barrier.wait(timeout=10)
            return services.create_document(
                actor=lead,
                number=number,
                title="Glucose assay",
                doc_type="procedure",
                owner_team=team,
            )

        return work

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(in_thread(create(n))) for n in ("SOP-CHEM-012", "sop-chem-012")]
        results = [outcome(future) for future in futures]
    assert sum(isinstance(r, Document) for r in results) == 1, results
    assert sum(isinstance(r, ValidationError) for r in results) == 1, results
    assert Document.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_an_approval_after_its_capability_is_removed_is_refused(in_review, director):
    """The removal holds the account's access gate (accounts.acting.close_access): an approval
    that begins meanwhile waits for it, then reads the account without the capability."""
    document, version = in_review
    removal_holds = threading.Event()
    release = threading.Event()

    def remove():
        with transaction.atomic():
            close_access([director.pk])
            director.user_permissions.clear()
            removal_holds.set()
            release.wait(timeout=10)

    def approve():
        removal_holds.wait(timeout=10)
        return services.approve_version(
            actor=director,
            document=document,
            version_id=version.pk,
            expected_revision=document.revision,
            reason="Checked the draft and its file.",
        )

    with ThreadPoolExecutor(2) as pool:
        removing = pool.submit(in_thread(remove))
        approving = pool.submit(in_thread(approve))
        removal_holds.wait(timeout=10)
        assert not approving.done()  # waits for the removal's gate
        release.set()
        removing.result(timeout=30)
        result = outcome(approving)
    assert isinstance(result, PermissionDenied), result
    assert not SignOff.objects.exists() and fresh(version).state == "in_review"
