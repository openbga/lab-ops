"""Overlapping demo grants and activity on an account the grant step is holding.

Adopted from the independent review's third confirmation round (report
.local/review-history/emergency-access-confirm3.md, outside the repository). One expectation is
adapted to the resolution: the grant step serializes on the seed's advisory lock rather than on the
holders' rows, so an overlapping run waits even when no holder exists."""

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.test import Client
from django.urls import reverse

from accounts import grant_ends, signin_history
from accounts.models import AccountSession, SignInEvent, SignInFactor, User
from core.management.commands import seed_demo
from core.models import AccessKind, AccessRecord, Lab
from desk import story
from desk.tests import test_emergency_access as cases
from request_forms.tests.conftest import PASSWORD
from tests import test_demo_reset_locking as reset_cases
from tests import test_review_emergency_access_confirm as previous
from tests.test_review_access_signoff import on_database_connection, waits_for_this_transaction
from tests.test_review_emergency_access_confirm2 import seed_rows

pytestmark = pytest.mark.django_db(transaction=True)
demo_env = reset_cases.demo_env
make_user = cases.make_user
patient_ticket = cases.patient_ticket
portal_user = cases.portal_user
pickup = cases.pickup
capable = cases.capable
lis = cases.lis
clinic = cases.clinic
pickup_category = cases.pickup_category
catalog = cases.catalog
group = cases.group
logistics = cases.logistics


@pytest.mark.parametrize(
    "roles", previous.SEED_SUBSETS, ids=lambda roles: "-".join(roles) or "empty"
)
@pytest.mark.parametrize("caller_atomic", [False, True], ids=["standalone", "caller-transaction"])
def test_overlapping_grant_steps_for_each_account_subset(roles, caller_atomic, make_user):
    accounts = previous.seed_accounts(make_user, roles)
    before = seed_rows()
    day = grant_ends.database_today()
    has_holder = "supervisor" in roles or "client_services" in roles
    first_lookup = (
        story.EMERGENCY_HOLDER
        if "client_services" in roles and "supervisor" not in roles
        else story.CAPABILITY_HOLDER
    )

    def seed(on_day):
        with transaction.atomic() if caller_atomic else nullcontext():
            if has_holder and "admin" not in roles:
                with pytest.raises(User.DoesNotExist):
                    story.grant_capability(on_day)
            else:
                story.grant_capability(on_day)

    with ThreadPoolExecutor(max_workers=1) as pool:
        second = None
        pid = Future()

        def overlap_at_lookup(execute, sql, params, many, execution):
            nonlocal second
            result = execute(sql, params, many, execution)
            if (
                second is None
                and sql.startswith("SELECT")
                and User._meta.db_table in sql
                and first_lookup in (params or ())
            ):
                # Only the first connection is instrumented. Even empty and refused steps
                # overlap before the first call can return or roll back its savepoint.
                second = pool.submit(
                    on_database_connection, pid, lambda: seed(day + timedelta(days=1))
                )
                # Adopted: the step now takes the seed's advisory lock, so a second run waits
                # whether or not a holder exists (the reviewer's row lock waited only on one).
                assert waits_for_this_transaction(pid.result(timeout=5), second)
            return result

        with connection.execute_wrapper(overlap_at_lookup):
            seed(day)
        assert second is not None
        second.result(timeout=15)
    if has_holder and "admin" not in roles:
        assert seed_rows() == before
    else:
        previous.assert_seed_grants(accounts, day)


@pytest.mark.parametrize("rollback", ["first", "second"])
def test_overlapping_callers_keep_only_the_committed_grants_and_end(rollback, make_user):
    accounts = previous.seed_accounts(make_user, ["admin", "supervisor", "client_services"])
    first_day = grant_ends.database_today()
    second_day = first_day + timedelta(days=1)
    pid = Future()

    def second_seed():
        with transaction.atomic():
            story.grant_capability(second_day)
            if rollback == "second":
                transaction.set_rollback(True)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            story.grant_capability(first_day)
            previous.assert_seed_grants(accounts, first_day)
            first_rows = seed_rows()
            other = pool.submit(on_database_connection, pid, second_seed)
            assert waits_for_this_transaction(pid.result(timeout=5), other)
            if rollback == "first":
                transaction.set_rollback(True)
        other.result(timeout=15)
    previous.assert_seed_grants(accounts, second_day if rollback == "first" else first_day)
    if rollback == "second":
        assert seed_rows() == first_rows


def observe_request(pool, operation):
    """Identify the request's live connection after Django's request-start cleanup."""
    pid = Future()

    def run():
        def identify(execute, sql, params, many, execution):
            if not pid.done() and User._meta.db_table in sql:
                pid.set_result(connection.connection.info.backend_pid)
            return execute(sql, params, many, execution)

        try:
            with connection.execute_wrapper(identify):
                return operation()
        finally:
            if not pid.done():
                pid.set_result(None)
            connections.close_all()

    work = pool.submit(run)
    backend = pid.result(timeout=10)
    if backend is None:
        work.result()
        pytest.fail("The request did not read the account")
    if not waits_for_this_transaction(backend, work):
        return work, None
    with connection.cursor() as cursor:
        # Report the type of wait without collecting statement text or bound values.
        cursor.execute(
            "SELECT strpos(query, %s) > 0 AND strpos(query, %s) > 0 "
            "FROM pg_stat_activity WHERE pid = %s",
            [User._meta.db_table, "FOR NO KEY UPDATE", backend],
        )
        account_lock = cursor.fetchone()[0]
    return work, "account row (FOR NO KEY UPDATE)" if account_lock else "another seed lock"


@pytest.mark.parametrize("entry", ["grant-step", "seed-command"])
def test_password_sign_in_finishes_while_seed_holds_existing_grants(
    entry, make_user, demo_env, monkeypatch
):
    accounts = previous.seed_accounts(make_user, ["admin", "client_services"])
    holder = accounts["client_services"]
    # A completed grant removes any first-time grant write from the measured transaction.
    story.grant_capability()
    if entry == "seed-command":
        # An existing demonstration laboratory takes the ordinary seed path past the seal check.
        Lab.objects.create(pk=1, name=seed_demo.DEMO_LAB_NAME)

    def sign_in():
        visitor = Client()
        response = visitor.post(
            reverse("account_login"), {"login": holder.username, "password": PASSWORD}
        )
        assert response.status_code == 302
        assert visitor.session["_auth_user_id"] == str(holder.pk)

    with ThreadPoolExecutor(max_workers=1) as pool:
        if entry == "seed-command":
            grant = story.grant_capability

            def observe_after_grants(day=None):
                nonlocal work, waited
                grant(day)
                # The command is still in its own transaction, before the story creates tickets.
                work, waited = observe_request(pool, sign_in)

            monkeypatch.setattr(story, "grant_capability", observe_after_grants)
            call_command("seed_demo", stdout=StringIO())
        else:
            with transaction.atomic():
                story.grant_capability()
                work, waited = observe_request(pool, sign_in)
        work.result(timeout=15)
    assert AccountSession.objects.get(user=holder).factor == SignInFactor.PASSWORD
    assert SignInEvent.objects.get(user=holder, kind=SignInEvent.Kind.SIGNED_IN).session
    assert waited is None, f"Password sign-in waited for the seed on {waited}"


def test_sign_in_history_and_session_inserts_commit_while_seed_holds_holder(make_user):
    accounts = previous.seed_accounts(make_user, ["admin", "supervisor", "client_services"])
    holders = [accounts["supervisor"], accounts["client_services"]]

    def write_records():
        for holder in holders:
            signin_history.record(
                holder, SignInEvent.Kind.FAILED, None, factor=SignInFactor.PASSWORD
            )
            AccountSession.objects.create(user_id=holder.pk, factor=SignInFactor.PASSWORD)

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        story.grant_capability()
        pid = Future()
        work = pool.submit(on_database_connection, pid, write_records)
        assert not waits_for_this_transaction(pid.result(timeout=5), work)
        work.result(timeout=15)
        for holder in holders:
            session = AccountSession.objects.get(user=holder, ended_at__isnull=True)
            assert SignInEvent.objects.get(user=holder, kind=SignInEvent.Kind.FAILED).factor
            assert (
                SignInEvent.objects.get(user=holder, kind=SignInEvent.Kind.SIGNED_IN).session
                == session.pk
            )


def test_ticket_read_commits_access_record_while_seed_holds_holder(make_user, patient_ticket):
    accounts = previous.seed_accounts(make_user, ["admin", "client_services"])
    holder = accounts["client_services"]
    ticket = patient_ticket[0]
    visitor = Client()
    visitor.force_login(holder)
    url = reverse("desk:request-detail", args=[ticket.pk])

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        story.grant_capability()
        work, waited = observe_request(pool, lambda: visitor.get(url))
        assert not waited
        assert work.result(timeout=15).status_code == 200
        row = AccessRecord.objects.get(account=holder, ticket_id=ticket.pk, kind=AccessKind.TICKET)
        assert row.capacity == AccessRecord.Capacity.LABORATORY
