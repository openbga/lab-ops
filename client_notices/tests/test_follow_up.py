"""Ticket intake for outstanding acknowledgements, including duplicate concurrent submissions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from client_notices import follow_up, services
from client_notices.models import FollowUp
from client_notices.selectors import today
from clients.models import Client, ClientSite, PortalAccess
from core.models import AuditEvent
from desk.models import Channel, EntryKind, RequestEntry, ServiceRequest
from taxonomy import terms
from taxonomy.models import RequestCategory

from .factories import post_notice

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def no_email(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"


@pytest.fixture
def manager():
    user = User.objects.create_user("supervisor", "supervisor@example.invalid")
    user.groups.add(Group.objects.get_or_create(name="supervisor")[0])
    return user


@pytest.fixture
def member():
    return User.objects.create_user(
        "office", "member@example.invalid", client=Client.objects.create(name="West office")
    )


@pytest.fixture
def category():
    return RequestCategory.objects.create(
        key="desk-hours",
        name="Office hours",
        parent=RequestCategory.objects.create(key="service-group", name="Service"),
    )


@pytest.fixture
def recipient(manager, member):
    return post_notice(manager, client=member.client, title="New opening times").recipients.get()


def create(actor, row, category, **overrides):
    return follow_up.create_follow_up(
        actor=actor,
        recipient_pk=row.pk,
        category_id=category.pk,
        drawn_terms=terms.drawn([category]),
        **overrides,
    )


def test_desk_ticket_audited_link_scope_and_immutable_history(client, manager, recipient, category):
    client.force_login(manager)
    notice = recipient.notice
    detail = reverse("client_notices:detail", args=[notice.pk])
    url = reverse("client_notices:follow-up", args=[recipient.pk])
    assert url in client.get(detail).text
    assert category.name in client.get(url).text
    data = {"category": category.pk, "category_terms": terms.drawn([category])}
    response = client.post(url, data)
    link = FollowUp.objects.get()
    ticket = link.ticket
    assert response.url == reverse("desk:request-detail", args=[ticket.pk])
    assert link.recipient == recipient and link.created_by == manager
    assert ticket.client == recipient.client and ticket.site is None
    assert ticket.channel == Channel.INTERNAL and ticket.created_by == manager
    note = RequestEntry.objects.get(request=ticket, kind=EntryKind.NOTE)
    assert note.author == manager and notice.number in note.body
    assert not RequestEntry.objects.filter(request=ticket, kind=EntryKind.REPLY).exists()
    for text in (notice.title, notice.body, recipient.user.email, recipient.user.username):
        assert text not in note.body and text not in ticket.subject
    event = AuditEvent.objects.get(action="client_notices.follow_up_created")
    assert event.actor == manager and event.object_id == str(notice.pk)
    assert event.after == {
        "ticket_id": ticket.pk,
        "recipient_id": recipient.pk,
        "follow_up_id": link.pk,
    }
    assert ticket.number in client.get(detail).text
    assert client.post(url, data).url == detail
    assert ServiceRequest.objects.count() == 1
    with pytest.raises(DatabaseError), transaction.atomic():
        FollowUp.objects.all().update(created_at=timezone.now())
    with pytest.raises(DatabaseError), transaction.atomic():
        FollowUp.objects.all().delete()
    # A ticket moved to a protected category cannot be opened from the notice either.
    RequestCategory.objects.filter(pk=category.pk).update(preset="privacy", is_restricted=True)
    page = client.get(detail).text
    assert ticket.number not in page and response.url not in page and url not in page


def test_site_must_be_current_and_original(client, manager, member, category):
    east, west, north = [
        ClientSite.objects.create(name=name, client=member.client)
        for name in ("East", "West", "North")
    ]
    ClientSite.objects.filter(pk=west.pk).update(name=east.name, code="WEST-2")
    access = PortalAccess.objects.create(user=member, client=member.client)
    access.sites.add(east, west)
    row = post_notice(manager, site_ids=[east.pk, west.pk, north.pk]).recipients.get()
    client.force_login(manager)
    url = reverse("client_notices:follow-up", args=[row.pk])
    assert "East (WEST-2)" in client.get(url).text
    access.sites.set([west, north])
    for invalid in (None, east.pk, north.pk):
        with pytest.raises(ValidationError, match="current site"):
            create(manager, row, category, site_id=invalid)
    assert create(manager, row, category, site_id=west.pk).site == west


@pytest.mark.parametrize(
    "state", ["withdrawn", "acknowledged", "inactive", "moved", "inactive_client"]
)
def test_stale_recipient_not_followed_up(manager, member, recipient, category, state):
    if state == "withdrawn":
        services.withdraw(manager, recipient.notice, reason="Changed hours.")
    elif state == "acknowledged":
        services.acknowledge(member, recipient.notice)
    elif state == "inactive":
        User.objects.filter(pk=member.pk).update(is_active=False)
    elif state == "moved":
        User.objects.filter(pk=member.pk).update(client=Client.objects.create(name="New office"))
    else:
        Client.objects.filter(pk=member.client_id).update(is_active=False)
    follow_up.prepare_follow_ups(manager, [recipient])
    assert not recipient.can_follow_up
    with pytest.raises(ValidationError):
        create(manager, recipient, category)
    assert not ServiceRequest.objects.exists()


def test_no_follow_up_for_optional_or_outside_dates(manager, member, category):
    for fields in (
        {"requires_acknowledgement": False},
        {"starts_on": today() + timedelta(days=1)},
        {"happened_at": timezone.now() - timedelta(days=2), "ends_on": today() - timedelta(days=1)},
    ):
        row = post_notice(manager, client=member.client, **fields).recipients.get()
        with pytest.raises(ValidationError):
            create(manager, row, category)


def test_guard_category_and_manager_access(client, manager, member, recipient, category):
    url = reverse("client_notices:follow-up", args=[recipient.pk])
    data = {"category": category.pk, "category_terms": terms.drawn([category])}
    client.force_login(member)
    assert client.get(url).status_code == client.post(url, data).status_code == 403
    with pytest.raises(PermissionDenied):
        create(member, recipient, category)
    client.force_login(manager)
    RequestCategory.objects.filter(pk=category.pk).update(is_restricted=True)
    stale = client.post(url, data)
    assert terms.CHANGED in stale.context["form"].errors["category"]
    assert int(stale.context["form"]["category"].value()) == category.pk
    RequestCategory.objects.filter(pk=category.pk).update(is_active=False)
    with pytest.raises(ValidationError, match="available"):
        create(manager, recipient, category)
    manager.groups.clear()
    with pytest.raises(PermissionDenied):
        create(manager, recipient, category)
    assert not ServiceRequest.objects.exists()


def test_audit_failure_undoes_creation(monkeypatch, manager, recipient, category):
    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(follow_up, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        create(manager, recipient, category)
    assert not ServiceRequest.objects.exists()
    assert not FollowUp.objects.exists()
    assert not AuditEvent.objects.filter(action="request.created").exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_creation_only_opens_one_ticket(manager, recipient, category):
    ready = Barrier(2)

    def open_ticket():
        try:
            ready.wait(timeout=10)
            return create(manager, recipient, category).number
        except ValidationError as exc:
            assert exc.messages == [follow_up.UNAVAILABLE]
            return None
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(open_ticket) for _ in range(2)]
        outcomes = [future.result(timeout=20) for future in futures]
    assert set(outcomes) == {None, ServiceRequest.objects.get().number}
    assert FollowUp.objects.count() == 1


def test_reverse_migration_cannot_drop_follow_up_history(manager, recipient, category):
    ticket = create(manager, recipient, category)
    with pytest.raises(DatabaseError, match="Cannot remove client notice"), transaction.atomic():
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate([("client_notices", "0002_delivery")])
    assert FollowUp.objects.get().ticket == ticket


def test_no_categories_and_new_region_limit(client, manager, recipient):
    from region_access.models import RegionPolicy

    client.force_login(manager)
    url = reverse("client_notices:follow-up", args=[recipient.pk])
    RequestCategory.objects.filter(parent__isnull=False).update(is_active=False)
    empty = client.get(url)
    assert "No categories available" in empty.text
    assert not empty.context["form"].has_categories
    RegionPolicy.objects.create(pk=1, is_enabled=True)
    assert client.get(url).status_code == client.post(url, {}).status_code == 403
    assert not ServiceRequest.objects.exists()
