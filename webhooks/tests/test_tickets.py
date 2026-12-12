"""Synthetic desk transactions and the connected system's ticket grants."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import OperationalError, connections, transaction
from django.utils import timezone

from accounts.models import User
from clients.models import Client, ClientContact, ClientSite, PortalAccess
from desk import mail, services
from desk.jobs import close_resolved_tickets
from desk.models import EntryKind, ServiceRequest, Status
from inbound.services import connect, lock_system, set_policy
from jobs.locks import is_lock_unavailable
from jobs.models import JobSettings
from links.models import ExternalSystem
from request_forms import definition
from request_forms.models import RequestTemplate
from request_forms.services import create_request_with_form
from taxonomy.models import RequestCategory
from ticket_mail import policy
from ticket_tasks.services import save_recipe
from webhooks import tickets
from webhooks.models import Delivery, Event
from webhooks.services import configure

pytestmark = pytest.mark.django_db


@pytest.fixture
def desk(settings):
    admin = User.objects.create_user("desk_admin", "admin@example.invalid")
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    org = Client.objects.create(name="Synthetic client", account_number="TEST1")
    site = ClientSite.objects.create(client=org, name="North")
    group = RequestCategory.objects.create(key="services", name="Services")
    category = RequestCategory.objects.create(
        key="questions", name="Questions", parent=group, client_may_raise=True
    )
    system = ExternalSystem.objects.create(key="partner", name="Partner")
    connection = connect(actor=admin, system_id=system.pk)
    connection = set_policy(
        actor=admin,
        connection_id=connection.pk,
        expected_revision=connection.revision,
        clients=[org],
        sites=[site],
        categories=[category],
        reason="Receive notices for site questions.",
    )
    url = "https://partner.example/updates"
    settings.WEBHOOK_DESTINATIONS = json.dumps({"dispatch": {"system": system.key, "url": url}})
    configure(
        actor=admin,
        connection_id=connection.pk,
        destination="dispatch",
        expected_revision=0,
        expected_url=url,
        events=[Event.OPENED, Event.STATUS, Event.CLOSED],
        reason="Follow changes to these tickets.",
    )

    def open_ticket(**changes):
        return services.create_request(
            **{
                "actor": admin,
                "category": category,
                "subject": "Synthetic scheduling question",
                "first_entry_kind": EntryKind.NOTE,
                "first_entry_body": "Tuesday or Wednesday?",
                "channel": "phone",
                "client": org,
                "site": site,
                **changes,
            }
        )

    return SimpleNamespace(
        admin=admin, org=org, site=site, category=category, connection=connection, open=open_ticket
    )


def change(actor, ticket, status):
    return services.change_status(
        actor=actor,
        request=ticket,
        expected_revision=ticket.revision,
        status=status,
        summary="Confirmed." if status == Status.RESOLVED else "",
    )


def events(ticket):
    return list(
        Delivery.objects.filter(ticket=ticket).order_by("pk").values_list("event", "revision")
    )


def test_opening_records_the_revision_after_form_tasks_start(desk):
    template = RequestTemplate.objects.create(key="visit", name="Visit", category=desk.category)
    save_recipe(
        actor=desk.admin,
        template_id=template.pk,
        title="Confirm schedule",
        key="schedule",
        expected_revision=1,
    )
    ticket = create_request_with_form(
        actor=desk.admin,
        template=template,
        expected_definition=definition.token(template),
        values={},
        channel="phone",
        client=desk.org,
        site=desk.site,
        first_entry_kind=EntryKind.NOTE,
    )
    ticket.refresh_from_db()
    assert ticket.revision == 2
    assert events(ticket) == [(Event.OPENED, ticket.revision)]


def test_portal_and_staff_replies_only_record_actual_transitions(desk):
    user = User.objects.create_user("visitor", "visitor@example.invalid", client=desk.org)
    PortalAccess.objects.create(user=user, client=desk.org).sites.add(desk.site)
    ticket = desk.open(actor=user)
    delivery = Delivery.objects.get()
    assert delivery.number == ticket.number
    assert delivery.status_code == ""
    for actor, status in [
        (desk.admin, Status.WAITING_CLIENT),
        (desk.admin, Status.WAITING_CLIENT),
        (user, None),  # reopens
        (user, None),
    ]:
        services.add_entry(
            actor=actor,
            request=ticket,
            kind=EntryKind.REPLY,
            expected_revision=ticket.revision,
            new_status=status,
            body="Confirming the schedule.",
        )
        ticket.refresh_from_db()
    ticket = change(desk.admin, ticket, Status.RESOLVED)
    ticket = change(desk.admin, ticket, Status.CLOSED)
    assert events(ticket) == [
        (Event.OPENED, 1),
        (Event.STATUS, 2),
        (Event.STATUS, 4),
        (Event.STATUS, 6),
        (Event.CLOSED, 7),
    ]


def test_email_intake_and_reply_use_the_same_events(desk, monkeypatch):
    monkeypatch.setattr(policy, "available", lambda: True)
    mailbox = policy.save(
        actor=desk.admin,
        enabled=True,
        category=desk.category,
        text_categories=[],
        expected_revision=0,
        reason="Accept synthetic questions.",
    )
    contact = ClientContact.objects.create(
        client=desk.org, name="Visitor", email="visitor@example.invalid"
    )
    contact.sites.add(desk.site)
    message = dict(
        actor=mailbox.actor, contact=contact, site=desk.site, subject="Question", body="When?"
    )
    ticket = mail.deliver(**message, category=desk.category, ticket_id=None)
    change(desk.admin, ticket, Status.RESOLVED)
    reopened = mail.deliver(**message, category=None, ticket_id=ticket.pk)
    assert reopened.status == Status.OPEN
    assert events(ticket) == [(Event.OPENED, 1), (Event.STATUS, 2), (Event.STATUS, 3)]


def test_only_selected_events_go_to_each_receiver(desk, settings):
    url = "https://partner.example/archive"
    settings.WEBHOOK_DESTINATIONS = json.dumps(
        json.loads(settings.WEBHOOK_DESTINATIONS) | {"archive": {"system": "partner", "url": url}}
    )
    archive = configure(
        actor=desk.admin,
        connection_id=desk.connection.pk,
        destination="archive",
        expected_revision=0,
        expected_url=url,
        events=[Event.CLOSED],
        reason="Archive closures only.",
    )
    ticket = change(desk.admin, desk.open(), Status.RESOLVED)
    change(desk.admin, ticket, Status.CLOSED)
    assert archive.deliveries.get().event == Event.CLOSED
    assert Delivery.objects.filter(ticket=ticket, event=Event.CLOSED).count() == 2


def test_duplicate_only_closes_the_duplicate(desk):
    duplicate, continuing = desk.open(), desk.open()
    services.mark_duplicate(
        actor=desk.admin,
        request=duplicate,
        expected_revision=duplicate.revision,
        continuing=continuing,
        continuing_revision=continuing.revision,
        reason="Same question.",
    )
    assert events(duplicate) == [(Event.OPENED, 1), (Event.CLOSED, 2)]
    assert events(continuing) == [(Event.OPENED, 1)]


def test_bulk_rollback_and_automatic_close(desk):
    first, second = desk.open(), desk.open()
    assert (
        services.bulk_status(
            actor=desk.admin, selected={first.pk: 1, second.pk: 1}, status=Status.WAITING_CLIENT
        )
        == 2
    )
    first.refresh_from_db()
    first = change(desk.admin, first, Status.RESOLVED)
    with pytest.raises(ValidationError):
        services.bulk_close(actor=desk.admin, selected={first.pk: 3, second.pk: 2})
    assert events(first) == [(Event.OPENED, 1), (Event.STATUS, 2), (Event.STATUS, 3)]
    assert events(second) == [(Event.OPENED, 1), (Event.STATUS, 2)]
    JobSettings.objects.update_or_create(pk=1, defaults={"close_resolved_after_days": 1})
    ServiceRequest.objects.filter(pk=first.pk).update(
        resolved_at=timezone.now() - timedelta(days=2)
    )
    assert close_resolved_tickets() == {"closed": 1}
    assert events(first)[-1] == (Event.CLOSED, 4)


def test_ticket_scope_and_new_grants_do_not_backfill_events(desk):
    other = ClientSite.objects.create(client=desk.org, name="South")
    desk.open(site=None)
    ticket = desk.open(site=other)
    assert not Delivery.objects.exists()
    set_policy(
        actor=desk.admin,
        connection_id=desk.connection.pk,
        expected_revision=desk.connection.revision,
        clients=[desk.org],
        sites=[other],
        categories=[desk.category],
        reason="Switch sites.",
    )
    change(desk.admin, ticket, Status.WAITING_CLIENT)
    assert events(ticket) == [(Event.STATUS, 2)]


@pytest.mark.parametrize("withdraw", ["org", "site", "category", "restricted", "grants"])
def test_scope_is_checked_for_each_change_and_pending_delivery(desk, withdraw):
    ticket = desk.open()
    delivery = Delivery.objects.get()
    lock_system(desk.connection.system_id, shared=True)
    assert tickets.permitted(delivery)
    if withdraw == "grants":
        set_policy(
            actor=desk.admin,
            connection_id=desk.connection.pk,
            expected_revision=desk.connection.revision,
            reason="Stop sharing tickets.",
        )
    elif withdraw == "restricted":
        RequestCategory.objects.filter(pk=desk.category.pk).update(is_restricted=True)
    else:
        item = getattr(desk, withdraw)
        type(item).objects.filter(pk=item.pk).update(is_active=False)
    assert not tickets.permitted(delivery)
    change(desk.admin, ticket, Status.WAITING_CLIENT)
    assert events(ticket) == [(Event.OPENED, 1)]


def test_delivery_rechecks_site_after_taking_scope_locks(desk, monkeypatch):
    desk.open()
    delivery = Delivery.objects.get()
    lock_system(desk.connection.system_id, shared=True)
    original = tickets.share_lock

    def deactivate_before_lock(model, pks, **kwargs):
        if model is ClientSite:
            ClientSite.objects.filter(pk=desk.site.pk).update(is_active=False)
        return original(model, pks, **kwargs)

    monkeypatch.setattr(tickets, "share_lock", deactivate_before_lock)
    assert not tickets.permitted(delivery)


def test_no_queries_for_an_unconfigured_deployment(desk, settings, django_assert_num_queries):
    settings.WEBHOOK_DESTINATIONS = "{}"
    ticket = desk.open()
    with django_assert_num_queries(0):
        tickets.opened(ticket)
    assert not Delivery.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_delivery_keeps_ticket_and_scope_rows_stable(desk):
    ticket = desk.open()
    delivery = Delivery.objects.get()

    def try_changing_scope():
        try:
            for item in (ticket, desk.category, desk.org, desk.site):
                with pytest.raises(OperationalError) as error, transaction.atomic():
                    type(item).objects.select_for_update(nowait=True).get(pk=item.pk)
                assert is_lock_unavailable(error.value)
        finally:
            connections.close_all()

    with transaction.atomic():
        lock_system(desk.connection.system_id, shared=True)
        assert tickets.permitted(delivery)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(try_changing_scope).result(timeout=10)
