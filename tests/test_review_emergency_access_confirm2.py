"""Repeatability of the demo grant step and confirmation fields on an early refusal.

Adopted from the independent review's second confirmation round (report
.local/review-history/emergency-access-confirm2.md, outside the repository)."""

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from datetime import timedelta

import pytest
from django.db import connection, transaction
from django.test import Client
from django.urls import reverse

from accounts import grant_ends
from accounts.models import CapabilityEnd, User
from core.models import AuditEvent
from desk import emergency_views, story
from desk.models import EmergencyAccess
from desk.tests import test_emergency_access as cases
from request_forms.tests.conftest import PASSWORD
from tests import test_review_emergency_access_confirm as previous
from tests.test_review_access_signoff import on_database_connection, waits_for_this_transaction
from tests.test_review_emergency_access import START_FIELDS
from tests.test_review_reveal_and_notices_confirm2 import factor_form

pytestmark = pytest.mark.django_db
make_user = cases.make_user
catalog = cases.catalog
group = cases.group
logistics = cases.logistics
pickup_category = cases.pickup_category
pickup = cases.pickup
clinic = cases.clinic
portal_user = cases.portal_user
capable = cases.capable
eligible = cases.eligible
patient_ticket = cases.patient_ticket
lis = cases.lis

TRANSACTIONS = [
    pytest.param(False, id="caller-transaction"),
    pytest.param(True, id="standalone", marks=pytest.mark.django_db(transaction=True)),
]


def seed_rows():
    """Include identities, timestamps and payloads so replacing a row is observable."""
    return tuple(
        list(queryset.order_by("pk").values())
        for queryset in (
            User.user_permissions.through.objects.all(),
            AuditEvent.objects.filter(
                action__in=["account.capability_granted", "account.capability_end_set"]
            ),
            CapabilityEnd.objects.all(),
        )
    )


@pytest.mark.parametrize(
    "roles", previous.SEED_SUBSETS, ids=lambda roles: "-".join(roles) or "empty"
)
@pytest.mark.parametrize("standalone", TRANSACTIONS)
def test_two_grant_calls_keep_the_same_rows_for_each_demo_account_subset(
    roles, standalone, make_user
):
    accounts = previous.seed_accounts(make_user, roles)
    day = grant_ends.database_today()
    initial = seed_rows()
    with nullcontext() if standalone else transaction.atomic():
        assert connection.get_autocommit() == standalone
        for offset in (0, 1):
            try:
                story.grant_capability(day + timedelta(days=offset))
            except User.DoesNotExist:
                # No actor can create an attributed grant. The caller may catch the refusal.
                if "admin" in accounts or not accounts:
                    raise
            if accounts and "admin" not in accounts:
                assert seed_rows() == initial
            else:
                previous.assert_seed_grants(accounts, day)
            if offset == 0:
                first = seed_rows()
            else:
                assert seed_rows() == first
    assert seed_rows() == first


@pytest.mark.parametrize("standalone", TRANSACTIONS)
def test_failure_after_writing_the_end_event_rolls_back_the_whole_grant_step(
    standalone, make_user, monkeypatch
):
    accounts = previous.seed_accounts(make_user, ["admin", "supervisor", "client_services"])
    day = grant_ends.database_today()
    initial = seed_rows()
    original = story.record_event

    def refuse_last_event(**fields):
        event = original(**fields)
        if event.action == "account.capability_end_set":
            # All three grants and the end actually reached the database in this transaction.
            previous.assert_seed_grants(accounts, day)
            raise RuntimeError("Synthetic seed interruption")
        return event

    with nullcontext() if standalone else transaction.atomic():
        assert connection.get_autocommit() == standalone
        with monkeypatch.context() as patch:
            patch.setattr(story, "record_event", refuse_last_event)
            with pytest.raises(RuntimeError, match="Synthetic seed interruption"):
                story.grant_capability(day)
        assert seed_rows() == initial
        story.grant_capability(day)
    previous.assert_seed_grants(accounts, day)


@pytest.mark.django_db(transaction=True)
def test_caller_rollback_after_success_returns_all_seed_rows_to_their_prior_state(make_user):
    accounts = previous.seed_accounts(make_user, ["admin", "supervisor"])
    day = grant_ends.database_today()
    story.grant_capability(day)
    initial = seed_rows()
    accounts.update(previous.seed_accounts(make_user, ["client_services"]))
    with transaction.atomic():
        story.grant_capability(day)
        previous.assert_seed_grants(accounts, day)
        transaction.set_rollback(True)
    assert seed_rows() == initial
    story.grant_capability(day)
    previous.assert_seed_grants(accounts, day)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("caller_atomic", [False, True], ids=["standalone", "caller-transaction"])
def test_overlapping_grant_steps_record_the_single_new_grant_once(
    caller_atomic, make_user, monkeypatch
):
    accounts = previous.seed_accounts(make_user, ["admin", "client_services"])
    day = grant_ends.database_today()
    original = story.record_event
    second_run = []

    def seed():
        with transaction.atomic() if caller_atomic else nullcontext():
            story.grant_capability(day)

    with ThreadPoolExecutor(max_workers=1) as pool:

        def overlap(**fields):
            event = original(**fields)
            if event.action == "account.capability_granted" and not second_run:
                pid = Future()
                # Keep the first seed open after writing its grant. Observe the second
                # transaction's wait or completion before letting the first one commit.
                second_run.append(pool.submit(on_database_connection, pid, seed))
                waits_for_this_transaction(pid.result(timeout=5), second_run[0])
            return event

        monkeypatch.setattr(story, "record_event", overlap)
        seed()
        assert len(second_run) == 1
        second_run[0].result(timeout=15)
    holder = accounts["client_services"]
    assert list(holder.user_permissions.values_list("codename", flat=True)) == [
        story.EMERGENCY_CAPABILITY
    ]
    events = AuditEvent.objects.filter(
        action="account.capability_granted", object_id=str(holder.pk)
    )
    assert list(events.values_list("actor_id", "after")) == [
        (accounts["admin"].pk, {"capability": story.EMERGENCY_CAPABILITY})
    ]


@pytest.mark.confirmation
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "factor_change, invalid_input",
    [
        ("gain", "empty-password"),
        ("gain", "wrong-password"),
        ("loss", "empty-code"),
        ("loss", "wrong-code"),
    ],
)
def test_early_confirmation_refusal_keeps_the_sent_fields_then_reads_current_methods(
    factor_change, invalid_input, eligible, patient_ticket, client, monkeypatch
):
    url = cases.start_url(patient_ticket[0])
    client.force_login(eligible)
    second = Client()
    gaining = factor_change == "gain"
    route = "mfa_activate_totp" if gaining else "mfa_deactivate_totp"
    enrollment = factor_form(second, eligible, route)
    password = b'name="confirm_password"'
    code = b'name="confirm_code"'
    first = client.get(url)
    assert first.status_code == 200 and password in first.content
    assert (code in first.content) == (not gaining)

    def change_method():
        result = second.post(reverse(route), enrollment)
        expected = "mfa_view_recovery_codes" if gaining else "mfa_index"
        assert result.status_code == 302 and result.url == reverse(expected)

    data = dict(START_FIELDS)
    if invalid_input == "wrong-password":
        data["confirm_password"] = "incorrect entry"
    if not gaining:
        data["confirm_password"] = PASSWORD
    if invalid_input == "wrong-code":
        data["confirm_code"] = "incorrect entry"
    original = emergency_views._draw
    with ThreadPoolExecutor(max_workers=1) as pool, monkeypatch.context() as patch:

        def change_before_redraw(request, pk, form):
            field = "confirm_password" if gaining else "confirm_code"
            assert not form.confirmed_now and form.has_error(field)
            pool.submit(on_database_connection, Future(), change_method).result(timeout=15)
            return original(request, pk, form)

        patch.setattr(emergency_views, "_draw", change_before_redraw)
        refused = client.post(url, data)
    assert refused.status_code == 200 and START_FIELDS["explanation"].encode() in refused.content
    assert password in refused.content and (code in refused.content) == (not gaining)
    assert not EmergencyAccess.objects.exists()
    assert not AuditEvent.objects.filter(action="emergency_access.started").exists()
    current = client.get(url)
    assert current.status_code == 200 and password in current.content
    assert (code in current.content) == gaining
    retry = client.post(url, {**START_FIELDS, "confirm_password": PASSWORD})
    if gaining:
        assert retry.status_code == 200 and retry.context["form"].has_error("confirm_code")
        assert not EmergencyAccess.objects.exists()
        assert not AuditEvent.objects.filter(action="emergency_access.started").exists()
    else:
        assert retry.status_code == 302
        use = EmergencyAccess.objects.get(user=eligible, ticket=patient_ticket[0])
        assert AuditEvent.objects.get(action="emergency_access.started").object_id == str(use.pk)
