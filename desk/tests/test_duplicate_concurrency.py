"""Confirming a duplicate uses the two current tickets in one transaction."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from desk import services
from desk.models import EntryKind, ServiceRequest, Status
from desk.selectors import staff_requests

from .test_contract import new_request
from .test_review_assignment_lock_order_verify3 import Session

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def pair(agent, category, clinic):
    source = new_request(agent, category, client=clinic, subject="Second report of a delay")
    continuing = new_request(agent, category, client=clinic, subject="First report of a delay")
    return source, continuing


def _mark(actor, source, continuing):
    return services.mark_duplicate(
        actor=actor,
        request=source,
        expected_revision=source.revision,
        continuing=continuing,
        continuing_revision=continuing.revision,
        reason="Both calls describe the same delay.",
    )


def _confirmation_during_change(change, confirm):
    with transaction.atomic():
        change()
        attempt = Session(confirm).start()
        waiting = attempt.waiting_or_ended()
    attempt.join()
    assert waiting == "waiting", attempt.error
    return attempt.error


@pytest.mark.parametrize("edited", [0, 1], ids=["source", "continuing"])
def test_confirmation_waits_for_an_edit_to_either_ticket(agent, make_user, pair, edited):
    colleague = make_user("ticket_editor", "client_services")
    ticket = pair[edited]

    def add_note():
        services.add_entry(
            actor=colleague,
            request=ticket,
            expected_revision=ticket.revision,
            kind=EntryKind.NOTE,
            body="The client's dispatch office called back.",
        )

    error = _confirmation_during_change(add_note, lambda: _mark(agent, *pair))

    assert isinstance(error, ValidationError), error
    assert "changed" in str(error).lower()
    for index, request in enumerate(pair):
        revision = request.revision + (index == edited)
        request.refresh_from_db()
        assert (request.status, request.duplicate_of_id, request.revision) == (
            Status.OPEN,
            None,
            revision,
        )
    assert ticket.entries.filter(body="The client's dispatch office called back.").exists()


def test_reciprocal_confirmations_lock_in_the_same_order(agent, make_user, pair):
    first, second = pair
    colleague = make_user("other_duplicate_reviewer", "client_services")

    with transaction.atomic():
        ServiceRequest.objects.select_for_update(of=("self",)).get(pk=first.pk)
        # This confirmation starts with the higher-numbered source. It must wait before
        # acquiring that row, otherwise the two confirmations can deadlock.
        reciprocal = Session(lambda: _mark(colleague, second, first)).start()
        waiting = reciprocal.waiting_or_ended()
        _mark(agent, first, second)

    assert reciprocal.join() == "refused", reciprocal.error
    assert waiting == "waiting"
    assert "changed" in str(reciprocal.error).lower()
    first.refresh_from_db()
    second.refresh_from_db()
    assert (first.status, first.duplicate_of_id) == (Status.CLOSED, second.pk)
    assert (second.status, second.duplicate_of_id) == (Status.OPEN, None)


def test_confirmation_refuses_a_ticket_that_leaves_scope_during_the_wait(
    agent, make_user, pair, privacy_category
):
    source, continuing = pair
    supervisor = make_user("scope_editor", "supervisor")
    assert staff_requests(agent).filter(pk=continuing.pk).exists()

    def restrict():
        services.update_properties(
            actor=supervisor,
            request=continuing,
            expected_revision=continuing.revision,
            category=privacy_category,
            priority=continuing.priority,
        )

    error = _confirmation_during_change(restrict, lambda: _mark(agent, source, continuing))

    assert isinstance(error, PermissionDenied), error
    assert continuing.number not in str(error)
    assert continuing.subject not in str(error)
    assert not staff_requests(agent).filter(pk=continuing.pk).exists()
    source.refresh_from_db()
    assert (source.status, source.duplicate_of_id) == (Status.OPEN, None)
