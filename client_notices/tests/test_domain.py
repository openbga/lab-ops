"""Publication, visibility and attributed history against PostgreSQL."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone

from accounts.models import User
from client_notices import selectors, services
from client_notices.models import Acknowledgement, Notice, Recipient, Withdrawal
from clients.models import Client, ClientSite, OrganizationType, PortalAccess
from core.models import AuditEvent

from .factories import post_notice

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def no_email(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"


def _account(name, *, client=None, role=None):
    user = User.objects.create_user(name, f"{name}@example.invalid", client=client)
    if role:
        user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


@pytest.fixture
def manager():
    return _account("sam", role="supervisor")


@pytest.fixture
def organization():
    return Client.objects.create(name="Birch Office", organization_type=OrganizationType.OTHER)


@pytest.fixture
def member(organization):
    return _account("lee", client=organization)


def test_audience_limit_applies_at_review_and_before_taking_gates(
    manager, member, draft, monkeypatch
):
    monkeypatch.setattr(services, "MAX_RECIPIENTS", 1)
    fields = {**draft, "client_ids": [], "organization_types": [OrganizationType.OTHER]}
    preview = services.preview(manager, **fields)
    _account("another_reader", client=member.client)
    with pytest.raises(ValidationError, match="smaller audience"):
        services.preview(manager, **fields)
    with pytest.raises(ValidationError, match="smaller audience"):
        services.publish(manager, token=preview.token, **fields)
    assert not Notice.objects.exists()


def test_organization_notice_and_one_acknowledgement(manager, member):
    notice = post_notice(manager, client=member.client)
    assert notice.recipient_count == 1
    assert selectors.portal_recipients(member).get().notice == notice
    assert notice.recipient_count == selectors.eligible_recipients().count()
    ack = services.acknowledge(member, notice)
    assert services.acknowledge(member, notice) == ack
    withdrawal = services.withdraw(manager, notice, reason="Office times changed.")
    assert withdrawal.notice == notice
    assert not selectors.portal_recipients(member).exists()
    with pytest.raises(PermissionDenied):
        services.acknowledge(member, notice)
    events = AuditEvent.objects.filter(object_type="client_notices.notice")
    assert list(events.values_list("actor_id", "action")) == [
        (manager.pk, "client_notices.posted"),
        (member.pk, "client_notices.acknowledged"),
        (manager.pk, "client_notices.withdrawn"),
    ]
    assert events.last().reason == withdrawal.reason
    assert all(notice.body not in str(event.after) for event in events)


def test_original_site_intersection_required(manager, member, organization):
    east, west = [
        ClientSite.objects.create(client=organization, name=name) for name in ("East", "West")
    ]
    access = PortalAccess.objects.create(user=member, client=organization)
    access.sites.add(east)
    other = _account("alex", client=organization)
    PortalAccess.objects.create(user=other, client=organization, whole_organization=True)
    _account("unmatched", client=organization)
    notice = post_notice(manager, site_ids=[west.pk, east.pk, west.pk])
    assert notice.recipients.get(user=member).site_ids == [east.pk]
    assert notice.recipients.get(user=other).site_ids == [east.pk, west.pk]
    assert selectors.eligible_recipients().count() == 2
    access.sites.set([west])
    assert not selectors.portal_recipients(member).exists()
    with pytest.raises(PermissionDenied):
        services.acknowledge(member, notice)
    ClientSite.objects.filter(pk=east.pk).update(is_active=False)
    assert selectors.portal_recipients(other).exists()
    ClientSite.objects.filter(pk=west.pk).update(is_active=False)
    assert not selectors.eligible_recipients().exists()


@pytest.fixture
def draft(member):
    return {
        "title": "Updated hours",
        "body": "The office opens at ten.",
        "starts_on": selectors.today(),
        "client_ids": [member.client_id],
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"title": " "},
        {"body": "x" * 5001},
        {"starts_on": None},
        {"client_ids": []},
        {"site_ids": [1]},
        {"organization_types": ["other"]},
        {"client_ids": [], "organization_types": [""]},
        {"client_ids": [0]},
        {"client_ids": [2**65]},
    ],
)
def test_invalid_draft_cannot_be_reviewed(manager, draft, changes):
    with pytest.raises(ValidationError):
        services.preview(manager, **(draft | changes))


def test_only_named_active_targets_with_an_audience(manager, draft, organization):
    empty = Client.objects.create(name="Hill Office")
    closed = Client.objects.create(name="West Office", is_active=False)
    _account("closed", client=closed)
    site = ClientSite.objects.create(client=organization, name="Annex", is_active=False)
    for changes in (
        {"client_ids": [empty.pk]},
        {"client_ids": [organization.pk, closed.pk]},
        {"client_ids": [], "site_ids": [site.pk]},
        {"starts_on": selectors.today() - timedelta(days=1)},
        {"ends_on": selectors.today() - timedelta(days=1)},
    ):
        with pytest.raises(ValidationError):
            services.preview(manager, **(draft | changes))


def test_review_binds_actor_wording_target_and_exact_accounts(manager, draft, member):
    other = _account("admin", role="admin")
    token = services.preview(manager, **draft).token
    assert member.email not in token
    with pytest.raises(ValidationError):
        services.publish(other, token=token, **draft)
    for changes in (
        {"body": "Earlier hours"},
        {"requires_acknowledgement": True},
        {"starts_on": selectors.today() + timedelta(days=1)},
        {"client_ids": [], "organization_types": ["other"]},
    ):
        with pytest.raises(ValidationError):
            services.publish(manager, token=token, **(draft | changes))
    for invalid in ("", token[:-1], None):
        with pytest.raises(ValidationError):
            services.publish(manager, token=invalid, **draft)
    _account("new", client=member.client)
    User.objects.filter(pk=member.pk).update(is_active=False)
    with pytest.raises(ValidationError):
        services.publish(manager, token=token, **draft)
    assert not Notice.objects.exists()
    reviewed = services.preview(manager, **draft)
    posted = services.publish(manager, token=reviewed.token, **draft)
    with pytest.raises(ValidationError, match="already been posted"):
        services.publish(manager, token=reviewed.token, **draft)
    assert Notice.objects.get() == posted
    with pytest.raises(ValidationError):
        services.acknowledge(posted.recipients.get().user, posted)
    assert not Acknowledgement.objects.exists()


def test_type_audience_frozen_even_before_first_effective_day(manager, member, organization):
    other = Client.objects.create(name="Meadow", organization_type=OrganizationType.INTERNAL)
    second = _account("second", client=other)
    _account("untyped", client=Client.objects.create(name="Unassigned"))
    closed = _account("closed", client=other)
    User.objects.filter(pk=closed.pk).update(is_active=False)
    now = timezone.now()
    start = selectors.today(now) + timedelta(days=2)
    notice = post_notice(
        manager, organization_types=["internal", "other"], starts_on=start, ends_on=start
    )
    assert notice.recipient_count == 2
    assert notice.status == "Scheduled"
    assert not notice.recipients.filter(delivery__isnull=False).exists()
    assert not selectors.eligible_recipients(now=now).exists()
    later = _account("later", client=organization)
    active = now + timedelta(days=2)
    assert not selectors.portal_recipients(later, now=active).exists()
    assert set(selectors.eligible_recipients(now=active).values_list("user_id", flat=True)) == {
        member.pk,
        second.pk,
    }
    Client.objects.filter(pk=other.pk).update(organization_type="")
    assert selectors.portal_recipients(second, now=active).exists()
    User.objects.filter(pk=member.pk).update(client=other)
    assert not selectors.portal_recipients(member, now=active).exists()
    member.refresh_from_db()
    with pytest.raises(PermissionDenied):
        services.acknowledge(member, notice, happened_at=active)
    Client.objects.filter(pk=other.pk).update(is_active=False)
    assert not selectors.eligible_recipients(now=active).exists()


def test_deployment_calendar_not_viewers_zone(settings, manager, member):
    from datetime import UTC, datetime

    settings.TIME_ZONE = "America/New_York"
    midnight = datetime(2026, 2, 10, 5, tzinfo=UTC)
    start = midnight.date()
    with timezone.override("Asia/Tokyo"):
        notice = post_notice(
            manager,
            client=member.client,
            starts_on=start,
            ends_on=start,
            happened_at=midnight - timedelta(hours=1),
        )
        for offset, expected in ((-1, "Scheduled"), (0, "Active"), (23, "Active"), (24, "Expired")):
            moment = midnight + timedelta(hours=offset)
            assert selectors.portal_recipients(member, now=moment).exists() == (
                expected == "Active"
            )
            rows = selectors.with_status(selectors.staff_notices(manager), now=moment)
            assert rows.get().state == expected
        with pytest.raises(ValidationError):
            services.withdraw(
                manager, notice, reason="New hours", happened_at=midnight + timedelta(days=1)
            )


def test_all_region_role_required_at_read_and_write(manager, draft, member):
    from region_access.models import RegionGrant, RegionPolicy

    admin = _account("admin", role="admin")
    restricted = _account("staff", role="client_services")
    notice = post_notice(manager, client=member.client)
    reviewed = services.preview(manager, **draft)
    queryset = selectors.staff_notices(manager)
    RegionPolicy.objects.create(pk=1, is_enabled=True)
    assert not queryset.exists()
    RegionGrant.objects.create(user=admin, granted_by=admin)
    assert selectors.staff_notices(admin).get() == notice
    for actor in (restricted, member, manager):
        assert not selectors.can_manage(actor)
        with pytest.raises(PermissionDenied):
            services.preview(actor, **draft)
        with pytest.raises(PermissionDenied):
            services.publish(actor, token=reviewed.token, **draft)
        with pytest.raises(PermissionDenied):
            services.withdraw(actor, notice, reason="Office times changed.")
    admin.groups.clear()
    assert not selectors.can_manage(admin)


def test_failure_rolls_back_notice_recipients_and_history(manager, draft, monkeypatch):
    from client_notices import delivery

    def unavailable(notice):
        assert notice.recipients.count() == 1
        assert AuditEvent.objects.filter(action="client_notices.posted").exists()
        raise RuntimeError("Outbox unavailable")

    monkeypatch.setattr(delivery, "schedule_for_notice", unavailable)
    token = services.preview(manager, **draft).token
    with pytest.raises(RuntimeError, match="Outbox unavailable"):
        services.publish(manager, token=token, **draft)
    assert not Notice.objects.exists()
    assert not Recipient.objects.exists()
    assert not AuditEvent.objects.filter(action="client_notices.posted").exists()


def test_immutable_history_and_complete_frozen_audience(manager, member):
    from uuid import uuid4

    from django.db import connection

    notice = post_notice(manager, client=member.client)
    services.acknowledge(member, notice)
    with pytest.raises(ValidationError):
        services.withdraw(manager, notice, reason=" ")
    services.withdraw(manager, notice, reason="Office times changed.")
    with pytest.raises(ValidationError):
        services.withdraw(manager, notice, reason="Different hours")
    for model in (Notice, Recipient, Acknowledgement, Withdrawal):
        with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
            model.objects.update(id=123456)
        with (
            pytest.raises(DatabaseError, match="append-only"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(f"DELETE FROM {connection.ops.quote_name(model._meta.db_table)}")
        assert model.objects.count() == 1
    later = _account("later", client=member.client)
    with pytest.raises(DatabaseError, match="outside"), transaction.atomic():
        Recipient.objects.create(notice=notice, user=later, client=member.client)
    with pytest.raises(DatabaseError, match="outside"), transaction.atomic():
        Recipient.objects.create(notice_id=notice.pk + 1, user=later, client=member.client)
    with pytest.raises(DatabaseError, match="Incomplete"), transaction.atomic():
        notice.pk = None
        notice.preview_id = uuid4()
        notice.save(force_insert=True)
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS client_notices_audience IMMEDIATE")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["manager", "recipient", "new_member"])
def test_waiting_publication_rechecks_the_actor_and_entire_audience(
    manager, draft, member, monkeypatch, change
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from accounts.acting import close_access
    from documents.tests.test_concurrency import in_thread

    review = services.preview(manager, **draft)
    entering = Event()
    original = services.share_access

    def waiting(ids):
        entering.set()
        return original(ids)

    monkeypatch.setattr(services, "share_access", waiting)
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            close_access([member.pk, manager.pk])
            if change == "manager":
                manager.groups.clear()
            elif change == "recipient":
                member.is_active = False
                member.save(update_fields=["is_active"])
            else:
                _account("new", client=member.client)
            future = pool.submit(
                in_thread(lambda: services.publish(manager, token=review.token, **draft))
            )
            assert entering.wait(timeout=10)
        with pytest.raises(PermissionDenied if change == "manager" else ValidationError):
            future.result(timeout=10)
    assert not Notice.objects.exists()
    assert not AuditEvent.objects.filter(action="client_notices.posted").exists()


@pytest.mark.django_db(transaction=True)
def test_simultaneous_confirmation_and_acknowledgement_are_recorded_once(manager, member, draft):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from documents.tests.test_concurrency import in_thread, outcome

    draft["requires_acknowledgement"] = True
    review = services.preview(manager, **draft)

    def twice(work):
        start = Barrier(2)

        def race():
            start.wait(timeout=10)
            return work()

        with ThreadPoolExecutor(2) as pool:
            attempts = [pool.submit(in_thread(race)) for _ in range(2)]
            return [outcome(attempt) for attempt in attempts]

    posts = twice(lambda: services.publish(manager, token=review.token, **draft))
    assert sum(isinstance(item, ValidationError) for item in posts) == 1, posts
    notice = Notice.objects.get()
    assert notice in posts
    acknowledgements = twice(lambda: services.acknowledge(member, notice))
    assert acknowledgements == [Acknowledgement.objects.get()] * 2
    assert AuditEvent.objects.filter(action="client_notices.acknowledged").count() == 1


@pytest.mark.django_db(transaction=True)
def test_withdrawal_blocks_a_waiting_acknowledgement(manager, member, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from documents.tests.test_concurrency import in_thread

    notice = post_notice(manager, client=member.client)
    held = Event()
    hold_actor = services.hold_actor

    def entered(actor):
        account = hold_actor(actor)
        if account == member:
            held.set()
        return account

    monkeypatch.setattr(services, "hold_actor", entered)
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            services.withdraw(manager, notice, reason="Office hours unchanged.")
            future = pool.submit(in_thread(lambda: services.acknowledge(member, notice)))
            assert held.wait(timeout=10)
        with pytest.raises(PermissionDenied):
            future.result(timeout=10)
    assert not Acknowledgement.objects.exists()
    assert not AuditEvent.objects.filter(action="client_notices.acknowledged").exists()


def test_site_review_binds_the_sites_each_account_actually_matched(manager, member, draft):
    left, right = [
        ClientSite.objects.create(client=member.client, name=name) for name in ("Left", "Right")
    ]
    grant = PortalAccess.objects.create(user=member, client=member.client)
    grant.sites.add(left)
    draft.update(client_ids=[], site_ids=[left.pk, right.pk])
    review = services.preview(manager, **draft)
    grant.sites.set([right])
    with pytest.raises(ValidationError, match="Review"):
        services.publish(manager, token=review.token, **draft)
    assert not Notice.objects.exists()

    grant.ends_at = timezone.now() - timedelta(days=1)
    grant.save(update_fields=["ends_at"])
    with pytest.raises(ValidationError, match="No active"):
        services.preview(manager, **draft)
    # The expired site grant has no bearing on a whole-organization posting.
    notice = post_notice(manager, client=member.client)
    assert selectors.portal_recipients(member).get().notice == notice
