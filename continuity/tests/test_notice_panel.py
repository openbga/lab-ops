"""Internal service records never change the notice that clients can open."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from client_notices.models import Acknowledgement, Notice
from client_notices.services import withdraw
from client_notices.tests.factories import post_notice
from clients.models import Client
from continuity import services
from continuity.models import Kind
from jobs.models import Notice as Delivery

pytestmark = pytest.mark.django_db


@pytest.fixture
def portal_reader(make_user, settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
    organization = Client.objects.create(name="Example Office")
    return make_user("office_reader", client=organization)


def _log(actor, notice, hours):
    return services.create(
        actor=actor,
        notice=notice,
        title=f"Desk coverage {hours}",
        kind=Kind.LIMITED,
        started_at=timezone.now() - timedelta(hours=hours),
        affected="Afternoon service desk.",
        actions="Recorded the change in the rota.",
    )


def _open(client, notice):
    response = client.get(reverse("client_notices:detail", args=[notice.pk]))
    assert response.status_code == 200
    return response.content.decode()


def test_staff_notice_links_only_its_latest_five_and_keeps_withdrawn_links(
    client, manager, portal_reader, continuity_enabled
):
    notice = post_notice(manager, client=portal_reader.client)
    second = post_notice(manager, client=portal_reader.client, title="Service desk hours")
    client.force_login(manager)
    create = f"{reverse('continuity:create')}?notice={notice.pk}"
    listing = f"{reverse('continuity:list')}?notice={notice.pk}"
    empty = _open(client, notice)
    assert create in empty and "disruptions-heading" not in empty
    assert listing not in empty
    # Record the oldest disruption last. Filing order must not put it first.
    records = [_log(manager, notice, hours) for hours in range(1, 7)]
    other = _log(manager, second, 1)
    body = _open(client, notice)
    assert create in body and listing in body
    assert records[-1].number not in body and other.number not in body
    positions = [body.index(row.number) for row in records[:-1]]
    assert positions == sorted(positions)
    filtered = client.get(listing).content.decode()
    assert all(row.number in filtered for row in records)
    assert other.number not in filtered
    withdraw(manager, notice, reason="Hours changed again.")
    assert records[0].number in _open(client, notice)
    services.edit(
        actor=manager,
        disruption=records[0],
        expected_revision=records[0].revision,
        notice=second,
        reason="Linked the earlier notice in error.",
    )
    body = _open(client, notice)
    assert records[0].number not in body and listing not in body
    assert records[0].number in _open(client, second)
    continuity_enabled.is_enabled = False
    continuity_enabled.save()
    hidden = _open(client, notice)
    assert create not in hidden and "disruptions-heading" not in hidden
    assert records[1].number not in hidden


def test_adding_disruption_neither_contacts_clients_nor_changes_the_portal(
    client, portal_reader, manager, continuity_enabled
):
    notice = post_notice(manager, client=portal_reader.client)
    deliveries = Delivery.objects.count()
    record = _log(manager, notice, 1)
    assert Delivery.objects.count() == deliveries
    assert Notice.objects.count() == 1 and not Acknowledgement.objects.exists()
    client.force_login(portal_reader)
    for path in ("portal:home", "portal:notices", "portal:notice"):
        response = client.get(reverse(path, args=[notice.pk] if path == "portal:notice" else []))
        body = response.content.decode()
        assert response.status_code == 200 and notice.title in body
        for text in (
            record.title,
            record.number,
            record.affected,
            record.actions,
            'href="/continuity/',
        ):
            assert text not in body
    assert client.get(reverse("continuity:detail", args=[record.pk])).status_code in (403, 404)
