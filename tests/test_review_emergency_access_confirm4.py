"""Demo seed lock across commands, savepoints, and ordinary activity by the grant recipients.

Adopted from the independent review's fourth confirmation round (report
.local/review-history/emergency-access-confirm4.md, outside the repository)."""

from concurrent.futures import Future, ThreadPoolExecutor
from io import StringIO
from threading import current_thread

import pytest
from django.core.management import call_command
from django.db import connection, transaction
from django.test import Client
from django.urls import reverse

from accounts import acting, grant_ends
from accounts.models import AccountSession, SignInEvent, SignInFactor, User
from accounts.sessions import SESSION_KEY
from core import demo
from core.management.commands.seed_demo import seeded_authority
from core.models import AccessKind, AccessRecord
from desk import story
from request_forms.tests.conftest import PASSWORD
from tests import test_review_emergency_access_confirm as seed_cases
from tests import test_review_emergency_access_confirm3 as cases
from tests.test_review_access_signoff import on_database_connection, waits_for_this_transaction

pytestmark = pytest.mark.django_db(transaction=True)
demo_env = cases.demo_env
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


def waiter_on(key):
    """A backend waiting on this transaction for the specified two-key advisory lock."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
            "AND objsubid = 2 AND classid = %s AND objid = %s "
            "AND pg_backend_pid() = ANY(pg_blocking_pids(pid))",
            key,
        )
        return cursor.fetchone()


@pytest.mark.parametrize("command", ["seed_demo", "reset_demo"])
def test_command_reenters_seed_lock_and_serializes_standalone_grant(command, demo_env, monkeypatch):
    options = {}
    if command == "reset_demo":
        call_command("seed_demo", stdout=StringIO())
        monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
        options["interactive"] = False

    owner = current_thread()
    acquire = demo.hold_seed_lock
    acquisitions = []
    pid = Future()
    other = None
    seed_days = []
    grant = story._grant_capabilities

    def standalone_grant():
        # The waiter spans the remainder of a full synthetic demo installation.
        # Leave headroom for the data work while asserting the actual lock below.
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '180s'")
        story.grant_capability()

    with ThreadPoolExecutor(max_workers=1) as pool:

        def observe_acquisition():
            if current_thread() is owner:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT pg_current_xact_id()::text, EXISTS (SELECT FROM pg_locks "
                        "WHERE pid = pg_backend_pid() AND locktype = 'advisory' AND granted "
                        "AND objsubid = 2 AND classid = %s AND objid = %s)",
                        demo.SEED_LOCK,
                    )
                    acquisitions.append(cursor.fetchone())
            acquire()

        def overlap_grants(day):
            nonlocal other
            if current_thread() is owner:
                seed_days.append(day)
                other = pool.submit(on_database_connection, pid, standalone_grant)
                backend = pid.result(timeout=5)
                assert waits_for_this_transaction(backend, other)
                assert waiter_on(demo.SEED_LOCK) == (backend,)
            grant(day)

        monkeypatch.setattr(demo, "hold_seed_lock", observe_acquisition)
        monkeypatch.setattr(story, "_grant_capabilities", overlap_grants)
        call_command(command, stdout=StringIO(), **options)
        assert other is not None
        other.result(timeout=15)

    assert len({xid for xid, held in acquisitions}) == 1
    # Adapted (controlled documents): documents.seed's grant of the approval capabilities re-enters
    # the seed lock too, once, in the same transaction.
    assert [held for xid, held in acquisitions] == (
        [False, True, True] if command == "seed_demo" else [False, True, True, True]
    )
    assert len(seed_days) == 1
    accounts = {
        role: User.objects.get(username=f"demo_{role}")
        for role in ("admin", "supervisor", "client_services")
    }
    expected_grants = {
        (user.pk, capability)
        for user in accounts.values()
        for capability in seeded_authority(user.username)["capabilities"]
    }
    seed_cases.assert_seed_grants(accounts, seed_days[0], expected=expected_grants)


@pytest.mark.parametrize("already_held", [False, True], ids=["inner-lock", "outer-lock"])
def test_rolling_back_a_savepoint_releases_only_its_acquisition(already_held, make_user):
    accounts = seed_cases.seed_accounts(make_user, ["admin", "supervisor", "client_services"])
    day = grant_ends.database_today()
    pid = Future()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if already_held:
                demo.hold_seed_lock()
            with transaction.atomic():
                story.grant_capability(day)
                seed_cases.assert_seed_grants(accounts, day)
                other = pool.submit(
                    on_database_connection, pid, lambda: story.grant_capability(day)
                )
                backend = pid.result(timeout=5)
                assert waits_for_this_transaction(backend, other)
                assert waiter_on(demo.SEED_LOCK) == (backend,)
                transaction.set_rollback(True)
            if already_held:
                assert waits_for_this_transaction(backend, other)
                assert waiter_on(demo.SEED_LOCK) == (backend,)
            else:
                # The caller stays open while the second connection writes and commits.
                other.result(timeout=15)
                seed_cases.assert_seed_grants(accounts, day)
        other.result(timeout=15)
    seed_cases.assert_seed_grants(accounts, day)


@pytest.mark.parametrize("role", ["supervisor", "client_services"])
@pytest.mark.parametrize("stage", ["before-first-end", "after-first-end", "existing-grants"])
def test_holder_sign_in_and_session_during_each_grant_stage(role, stage, make_user, monkeypatch):
    accounts = seed_cases.seed_accounts(make_user, ["admin", "supervisor", "client_services"])
    holder = accounts[role]
    if stage == "existing-grants":
        story.grant_capability()

    def sign_in():
        visitor = Client()
        response = visitor.post(
            reverse("account_login"), {"login": holder.username, "password": PASSWORD}
        )
        assert response.status_code == 302
        session = visitor.session
        assert session["_auth_user_id"] == str(holder.pk)
        return session[SESSION_KEY]

    with ThreadPoolExecutor(max_workers=1) as pool:

        def observe():
            nonlocal work
            work, blocked = cases.observe_request(pool, sign_in)
            if role == "supervisor" and stage == "after-first-end":
                # Setting an end takes the account access gate until commit (grant_ends).
                assert blocked
                assert waiter_on((acting.ACCESS_GATE, holder.pk % acting.INT4))
            else:
                assert blocked is None
                assert AccountSession.objects.get(pk=work.result(timeout=15)).user_id == holder.pk

        with transaction.atomic():
            if stage == "before-first-end":
                write_end = story.end_capability

                def observe_then_end(day):
                    observe()
                    write_end(day)

                monkeypatch.setattr(story, "end_capability", observe_then_end)
            work = None
            story.grant_capability()
            if stage != "before-first-end":
                observe()
        session = AccountSession.objects.get(pk=work.result(timeout=15), user=holder)
    assert session.ended_at is None and session.factor == SignInFactor.PASSWORD
    assert (
        SignInEvent.objects.get(user=holder, kind=SignInEvent.Kind.SIGNED_IN).session == session.pk
    )


@pytest.mark.parametrize("role", ["supervisor", "client_services"])
@pytest.mark.parametrize("repeat", [False, True], ids=["new-grants", "existing-grants"])
def test_holders_open_ticket_and_commit_access_record_while_grant_is_open(
    role, repeat, make_user, patient_ticket
):
    accounts = seed_cases.seed_accounts(make_user, ["admin", "supervisor", "client_services"])
    holder = accounts[role]
    ticket = patient_ticket[0]
    visitor = Client()
    visitor.force_login(holder)
    session = visitor.session[SESSION_KEY]
    if repeat:
        story.grant_capability()

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        story.grant_capability()
        work, blocked = cases.observe_request(
            pool, lambda: visitor.get(reverse("desk:request-detail", args=[ticket.pk]))
        )
        assert blocked is None
        assert work.result(timeout=15).status_code == 200
        assert AccountSession.objects.filter(
            pk=session, user=holder, ended_at__isnull=True
        ).exists()
        access = AccessRecord.objects.get(
            account=holder, ticket_id=ticket.pk, kind=AccessKind.TICKET
        )
        assert access.capacity == AccessRecord.Capacity.LABORATORY
