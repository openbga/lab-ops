"""Verification of restricted-ticket opening, review status and ordinary download attribution."""

from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from unittest.mock import patch

import pytest
from allauth.account.adapter import get_adapter
from django.contrib.auth.models import Group
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from attachments.inspection import inspect_bytes
from attachments.services import add_entry_with_files
from audit_review import emergency as review
from core.models import AccessCapacity, AccessKind, AccessRecord, AuditEvent
from desk import emergency, emergency_views
from desk.models import EmergencyAccess, EmergencyKind, EntryKind, ServiceRequest
from desk.selectors import openable_requests
from desk.tests import test_emergency_restricted as sample
from teams.models import TeamMembership
from tests.test_review_access_signoff import on_database_connection, waits_for_this_transaction

pytestmark = pytest.mark.django_db

make_user = sample.make_user
catalog = sample.catalog
group = sample.group
logistics = sample.logistics
pickup_category = sample.pickup_category
pickup = sample.pickup
clinic = sample.clinic
portal_user = sample.portal_user
capable = sample.capable
lis = sample.lis
restricted = sample.restricted
eligible = sample.eligible
reviewer = sample.reviewer
supervisor = sample.supervisor


def test_a_portal_and_a_supervisor_download_the_same_reply_in_their_own_capacity(
    client, restricted, portal_user, supervisor
):
    ticket, _, _ = restricted
    entry = add_entry_with_files(
        actor=supervisor,
        request=ticket,
        expected_revision=ServiceRequest.objects.get(pk=ticket.pk).revision,
        kind=EntryKind.REPLY,
        body="The synthetic pickup slip is ready.",
        files=[inspect_bytes("pickup-slip.pdf", sample.PDF)],
    )
    address = reverse("attachments:download", args=[entry.attachments.get().pk])
    for account in (portal_user, supervisor):
        client.force_login(account)
        response = client.get(address)
        assert response.status_code == 200 and response.content == sample.PDF
    assert list(
        AccessRecord.objects.filter(ticket_id=ticket.pk, kind=AccessKind.FILE)
        .order_by("pk")
        .values_list("account_id", "capacity", "emergency_use_id")
    ) == [
        (portal_user.pk, AccessCapacity.CLIENT, None),
        (supervisor.pk, AccessCapacity.LABORATORY, None),
    ]


def test_group_grant_is_independent_of_an_ended_direct_grant(eligible, restricted):
    ticket, _, _ = restricted
    sample.opened(eligible, ticket)
    permission = eligible.user_permissions.get(codename="use_emergency_access")
    delegated = Group.objects.create(name="Synthetic duty staff")
    delegated.permissions.add(permission)
    CapabilityEnd.objects.create(
        user=eligible, permission=permission, ends_at=timezone.now() - timedelta(days=1)
    )
    pending = openable_requests(eligible).filter(pk=ticket.pk)
    assert not pending.exists()
    eligible.groups.add(delegated)
    assert pending.exists()
    eligible.groups.remove(delegated)
    assert not pending.exists()
    eligible.groups.add(delegated)
    assert pending.exists()


@pytest.mark.confirmation
@pytest.mark.parametrize("state", ["team", "unrestricted", "use", "team and use", "ended"])
def test_wrong_confirmation_is_checked_only_if_an_opening_is_needed(
    client, eligible, restricted, logistics, state
):
    ticket, _, _ = restricted
    client.force_login(eligible)
    url = sample.open_url(ticket)
    assert client.get(url).context["form"].confirming
    if state in {"use", "team and use"}:
        sample.opened(eligible, ticket)
    if state in {"team", "team and use"}:
        TeamMembership.objects.create(team=logistics, user=eligible)
    if state == "unrestricted":
        ticket.category.is_restricted = False
        ticket.category.save(update_fields=["is_restricted"])
    if state == "ended":
        sample.written_use(
            eligible, ticket, started_ago=timedelta(minutes=61), ends_in=-timedelta(minutes=1)
        )
    count = EmergencyAccess.objects.count()
    data = {"reason": "other", "explanation": sample.EXPLANATION, "confirm_password": "wrong"}
    with patch.object(
        type(get_adapter()), "reauthenticate", autospec=True, return_value=False
    ) as check:
        response = client.post(url, data)
    assert check.call_count == int(state == "ended")
    assert EmergencyAccess.objects.count() == count
    if state == "use":
        assert response.status_code == 302 and response.url == sample.detail_url(ticket)
    elif state == "ended":
        assert response.status_code == 200 and response.context["form"]["confirm_password"].errors
    else:
        assert response.status_code == 200 and response.context["readable"]
        assert response.context["form"] is None


@pytest.mark.confirmation
def test_a_redrawn_start_form_retains_the_submitted_reason(client, restricted, eligible, logistics):
    ticket, _, _ = restricted
    url = sample.open_url(ticket)
    client.force_login(eligible)
    assert client.get(url).context["form"].confirming
    membership = TeamMembership.objects.create(user=eligible, team=logistics)
    read = emergency_views._open_access

    def read_before_team_rotation(account, pk):
        result = read(account, pk)
        if membership.pk:
            membership.delete()
        return result

    data = {"reason": "other", "explanation": sample.EXPLANATION}
    with patch.object(emergency_views, "_open_access", side_effect=read_before_team_rotation):
        response = client.post(url, data)
    assert response.status_code == 200
    form = response.context["form"]
    assert form is not None and not EmergencyAccess.objects.exists()
    assert (form["reason"].value(), form["explanation"].value()) == ("other", sample.EXPLANATION)


@pytest.mark.confirmation
def test_patient_use_started_in_another_tab_returns_to_the_ticket(client, restricted, eligible):
    ticket, _, _ = restricted
    sample.opened(eligible, ticket)
    url = reverse("desk:request-emergency", args=[ticket.pk])
    client.force_login(eligible)
    assert client.get(url).context["form"].confirming
    emergency.start(
        actor=eligible, ticket_id=ticket.pk, reason="other", explanation=sample.EXPLANATION
    )
    data = {"reason": "other", "explanation": sample.EXPLANATION, "confirm_password": "wrong"}
    with patch.object(
        type(get_adapter()), "reauthenticate", autospec=True, return_value=False
    ) as check:
        response = client.post(url, data)
    assert EmergencyAccess.objects.count() == 2
    assert (response.status_code, response.get("Location"), check.call_count) == (
        302,
        sample.detail_url(ticket),
        0,
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("leader", "follower"),
    [
        (EmergencyKind.RESTRICTED_TICKET, EmergencyKind.RESTRICTED_TICKET),
        (EmergencyKind.PATIENT_INFORMATION, EmergencyKind.PATIENT_INFORMATION),
        (EmergencyKind.RESTRICTED_TICKET, EmergencyKind.PATIENT_INFORMATION),
    ],
)
@pytest.mark.parametrize("waiter_began_first", [False, True], ids=["later-clock", "earlier-clock"])
def test_queued_starts_record_each_needed_use_once(
    eligible, restricted, leader, follower, waiter_began_first
):
    ticket, _, _ = restricted
    if leader == EmergencyKind.PATIENT_INFORMATION:
        sample.opened(eligible, ticket)
    before = EmergencyAccess.objects.count()
    pid = Future()

    def start(kind):
        return emergency.start(
            actor=eligible,
            ticket_id=ticket.pk,
            kind=kind,
            reason="other",
            explanation=sample.EXPLANATION,
        )

    ready, proceed = Event(), Event()

    def wait_then_start():
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT transaction_timestamp()")
            ready.set()
            assert proceed.wait(8)
            return start(follower)

    with ThreadPoolExecutor(1) as pool:
        if waiter_began_first:
            work = pool.submit(on_database_connection, pid, wait_then_start)
            assert ready.wait(8)
        with transaction.atomic():
            first = start(leader)
            if not waiter_began_first:
                work = pool.submit(on_database_connection, pid, wait_then_start)
            proceed.set()
            assert waits_for_this_transaction(pid.result(5), work)
        if leader == follower:
            with pytest.raises(emergency.AlreadyInForce) as duplicate:
                work.result(15)
            assert duplicate.value.use == first
        elif waiter_began_first:
            with pytest.raises(ServiceRequest.DoesNotExist):
                work.result(15)
            assert start(follower).started_at > first.started_at
        else:
            second = work.result(15)
            assert second.kind == follower and second.started_at > first.started_at
    count = before + len({leader, follower})
    assert EmergencyAccess.objects.count() == count
    assert AuditEvent.objects.filter(action="emergency_access.started").count() == count


@pytest.mark.xfail(
    strict=True,
    reason="A display race kept as a known limit: the review tab reads a use's status by its end, "
    "so a use another transaction records while the page's own reading begins shows as In force "
    "there before its start reaches that reading's clock; the next page shows it as expected.",
)
@pytest.mark.django_db(transaction=True)
def test_review_tab_uses_the_same_interval_as_the_opening(client, eligible, restricted, reviewer):
    ticket, _, _ = restricted
    client.force_login(reviewer)
    url = reverse("access_review:emergency")
    with transaction.atomic(), connection.cursor() as cursor:
        # Match one_reading: the database clock starts at BEGIN, before the first
        # SELECT establishes the repeatable-read snapshot.
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with ThreadPoolExecutor(1) as pool:
            use = pool.submit(
                on_database_connection, Future(), lambda: sample.opened(eligible, ticket)
            ).result(15)
        cursor.execute("SELECT transaction_timestamp()")
        assert cursor.fetchone()[0] < use.started_at
        assert emergency.in_force(eligible, ticket.pk, use.kind) is None
        assert not openable_requests(eligible).filter(pk=ticket.pk).exists()
        response = client.get(url, {"status": review.Status.IN_FORCE})
        assert response.status_code == 200
        earlier_rows = [row.pk for row in response.context["page_obj"]]
    assert openable_requests(eligible).filter(pk=ticket.pk).exists()
    fresh = client.get(url, {"status": review.Status.IN_FORCE})
    assert [row.pk for row in fresh.context["page_obj"]] == [use.pk]
    assert earlier_rows == []


@pytest.mark.django_db(transaction=True)
def test_patient_controls_use_the_ticket_readings_clock(client, restricted, eligible):
    from request_forms.selectors import revealable

    ticket, answer, link = restricted
    opened = sample.opened(eligible, ticket)
    client.force_login(eligible)

    def start_patient_use():
        return emergency.start(
            actor=eligible, ticket_id=ticket.pk, reason="other", explanation=sample.EXPLANATION
        )

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with ThreadPoolExecutor(1) as pool:
            patient = pool.submit(on_database_connection, Future(), start_patient_use).result(15)
        cursor.execute("SELECT transaction_timestamp()")
        assert opened.started_at < cursor.fetchone()[0] < patient.started_at
        surface = client.get(sample.detail_url(ticket))
        assert surface.context["emergency"] == {"opened": opened, "use": None, "offer": True}
        assert revealable(eligible, answer.pk) == (None, None)
        assert (
            reverse("link_records:attachment-reveal", args=[link.pk]).encode()
            not in surface.content
        )
    fresh = client.get(sample.detail_url(ticket))
    assert fresh.context["emergency"] == {"opened": opened, "use": patient, "offer": False}
    assert revealable(eligible, answer.pk)[1] == patient
    assert reverse("link_records:attachment-reveal", args=[link.pk]).encode() in fresh.content


@pytest.mark.django_db(transaction=True)
def test_query_counts_for_ticket_find_and_download(client, eligible, restricted, supervisor):
    ticket, _, _ = restricted
    attachment = sample.with_file(supervisor, ticket)
    client.force_login(eligible)

    def measure(label, send, expected):
        assert send().status_code == expected
        with CaptureQueriesContext(connection) as queries:
            assert send().status_code == expected
        print(f"{label} = {len(queries)} SQL statements")

    measure("Find before opening", lambda: sample.find(client, ticket.number), 200)
    sample.opened(eligible, ticket)
    measure("Find during opening", lambda: sample.find(client, ticket.number), 302)
    measure("Opened ticket", lambda: client.get(sample.detail_url(ticket)), 200)
    address = reverse("attachments:download", args=[attachment.pk])
    measure("Opened file", lambda: client.get(address), 200)


def test_a_form_sent_after_joining_the_team_and_losing_the_grant_is_forbidden(
    client, eligible, restricted, logistics
):
    ticket, _, _ = restricted
    client.force_login(eligible)
    url = sample.open_url(ticket)
    assert client.get(url).context["form"] is not None
    TeamMembership.objects.create(user=eligible, team=logistics)
    sample.revoke(eligible, "use_emergency_access")
    response = client.post(url, {"reason": "other", "explanation": sample.EXPLANATION})
    assert response.status_code == 403
    assert not EmergencyAccess.objects.exists()
