"""Only laboratory-wide administrators can approve or stop a receiver."""

import json

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from accounts.models import User
from desk.models import ServiceRequest
from inbound.services import connect
from links.models import ExternalSystem
from locations.models import Region
from region_access.models import RegionGrant, RegionPolicy
from taxonomy.models import RequestCategory
from teams.models import Team
from webhooks.models import Delivery, Error, Event, State, Subscription

pytestmark = pytest.mark.django_db

ADDRESS = "https://receiver.example/hidden-path"


def receivers(url=ADDRESS):
    return json.dumps(
        {
            "dispatch": {"system": "partner", "url": url},
            "another": {"system": "elsewhere", "url": "https://elsewhere.example/updates"},
        }
    )


@pytest.fixture
def administrator():
    actor = User.objects.create_user("webhook-admin", "admin@example.invalid")
    actor.groups.add(Group.objects.get_or_create(name="admin")[0])
    return actor


@pytest.fixture
def system(client, settings, administrator):
    settings.WEBHOOK_DESTINATIONS = receivers()
    client.force_login(administrator)
    system = ExternalSystem.objects.create(key="partner", name="Example receiver")
    connect(actor=administrator, system_id=system.pk)
    return system


def url(system, action="detail", destination="dispatch"):
    args = [system.pk] if action == "detail" else [system.pk, destination]
    return reverse(f"webhooks:{action}", args=args)


def decision(client, page, events=None):
    response = client.get(page, headers={"X-VR-Form": "1"})
    assert "data-vr-form-page" in response.text
    assert "hidden-path" not in response.text
    data = {
        "original_state": response.context["form"].initial["original_state"],
        "reason": "Coordinate updates with the synthetic partner.",
    }
    if events is not None:
        data["events"] = events
    return data


def register(client, system):
    page = url(system, "configure")
    response = client.post(page, decision(client, page, [Event.OPENED]))
    assert response.status_code == 302 and response.url == url(system)
    return Subscription.objects.get(connection__system=system)


def test_registration_edit_and_stop_with_visible_history(client, system):
    connection = client.get(reverse("inbound_admin:detail", args=[system.pk]))
    assert url(system) in connection.text and "Outbound webhooks" in connection.text
    detail = client.get(url(system))
    assert "Available" in detail.text and "No deliveries yet" in detail.text
    assert "receiver.example" in detail.text and "hidden-path" not in detail.text
    assert "elsewhere.example" not in detail.text
    assert client.get(url(system, "configure", "another")).status_code == 404
    assert client.get(url(system, "stop")).status_code == 404
    assert client.post(url(system)).status_code == 405

    page = url(system, "configure")
    invalid = decision(client, page, [Event.OPENED])
    for field, value in (("reason", " "), ("events", []), ("events", ["unknown"])):
        response = client.post(page, invalid | {field: value})
        assert field in response.context["form"].errors
    assert not Subscription.objects.exists()

    sub = register(client, system)
    assert sub.events == [Event.OPENED] and sub.url == ADDRESS
    assert not sub.connection.tokens.exists()
    assert (
        "Change at least one setting" in client.post(page, decision(client, page, sub.events)).text
    )
    update = decision(client, page, [Event.CAPA, Event.CLOSED])
    assert client.post(page, update).status_code == 302
    assert "Reopen the form" in client.post(page, update).text
    sub.refresh_from_db()
    assert sub.events == [Event.CLOSED, Event.CAPA]
    stop = url(system, "stop")
    assert client.post(stop, update).status_code == 200
    assert client.post(stop, decision(client, stop)).status_code == 302
    sub.refresh_from_db()
    assert not sub.events
    result = client.get(url(system))
    assert "Register webhook dispatch" in result.text and "Stop webhook dispatch" not in result.text
    assert "Registered webhook" in result.text and "Edited webhook" in result.text
    assert "Stopped webhook" in result.text and update["reason"] in result.text


def test_changed_path_requires_review_even_when_host_is_unchanged(client, system, settings):
    sub = register(client, system)
    page = url(system, "configure")
    old = decision(client, page, [Event.NC])
    new_url = "https://receiver.example/replacement"
    settings.WEBHOOK_DESTINATIONS = receivers(new_url)
    stale = client.post(page, old)
    assert "Reopen the form" in stale.text and "Address changed" in stale.text
    assert old["reason"] in stale.text and "/replacement" not in stale.text
    sub.refresh_from_db()
    assert sub.url == ADDRESS
    assert "Address changed" in client.get(url(system)).text
    assert client.post(page, decision(client, page, sub.events)).status_code == 302
    sub.refresh_from_db()
    assert sub.url == new_url
    assert "Approved changed address" in client.get(url(system)).text


def test_stop_is_available_after_receiver_and_system_withdrawn(client, system, settings):
    sub = register(client, system)
    settings.WEBHOOK_DESTINATIONS = "{}"
    system.is_active = False
    system.save()
    detail = client.get(url(system))
    assert "Connection unavailable" in detail.text and "Stop webhook dispatch" in detail.text
    assert "Action unavailable" in client.get(url(system, "configure")).text
    stop = url(system, "stop")
    assert client.post(stop, decision(client, stop)).status_code == 302
    sub.refresh_from_db()
    assert not sub.events


def test_empty_receivers_and_unconnected_system(client, settings, system):
    settings.WEBHOOK_DESTINATIONS = "{}"
    assert "No receivers configured" in client.get(url(system)).text
    other = ExternalSystem.objects.create(key="unconnected", name="Unconnected")
    assert client.get(url(other)).status_code == 404


def test_routes_require_lab_wide_administrator_for_reads_and_writes(client, administrator, system):
    sub = register(client, system)
    stop = url(system, "stop")
    edit = url(system, "configure")
    actions = {stop: decision(client, stop), edit: decision(client, edit, [Event.NC])}
    staff = User.objects.create_user("webhook-staff", "staff@example.invalid")
    staff.groups.add(Group.objects.get_or_create(name="supervisor")[0])
    region = Region.objects.create(name="Synthetic region")
    RegionGrant.objects.create(user=administrator, region=region, granted_by=administrator)
    RegionPolicy.objects.create(is_enabled=True)
    for user in (staff, administrator):
        client.force_login(user)
        assert client.get(url(system)).status_code == 403
        for page, data in actions.items():
            assert client.get(page, headers={"X-VR-Form": "1"}).status_code == 403
            assert client.post(page, data).status_code == 403
    sub.refresh_from_db()
    assert sub.revision == 1 and sub.events == [Event.OPENED]
    RegionGrant.objects.create(user=administrator, region=None, granted_by=administrator)
    assert client.get(url(system)).status_code == 200


def test_delivery_outcomes_are_scoped_and_do_not_expose_record_details(
    client, administrator, system
):
    sub = register(client, system)
    ticket = ServiceRequest.objects.create(
        number="REQ-000919",
        category=RequestCategory.objects.create(key="requests", name="Requests"),
        team=Team.objects.create(slug="support", name="Support"),
        created_by=administrator,
        subject="Synthetic subject outside setup",
        channel="phone",
    )
    for revision, (state, attempts, error) in enumerate(
        [
            (State.WAITING, 0, ""),
            (State.WAITING, 1, Error.UNAVAILABLE),
            (State.SENT, 2, ""),
            (State.NOT_SENT, 0, ""),
            (State.FAILED, 8, Error.RESPONSE),
        ],
        start=1,
    ):
        Delivery.objects.create(
            subscription=sub,
            subscription_revision=sub.revision,
            event=Event.OPENED,
            ticket=ticket,
            number=ticket.number,
            revision=revision,
            state=state,
            attempts=attempts,
            last_error=error,
        )
    response = client.get(url(system))
    assert ticket.number not in response.text and ticket.subject not in response.text
    for label in (
        "Waiting",
        "Retrying",
        "Sent",
        "Not sent",
        "Failed",
        Error.UNAVAILABLE.label,
        Error.RESPONSE.label,
    ):
        assert label in response.text
    other = ExternalSystem.objects.create(key="elsewhere", name="Another system")
    connect(actor=administrator, system_id=other.pk)
    other_page = client.get(url(other))
    assert "No deliveries yet" in other_page.text and "Registered webhook" not in other_page.text
