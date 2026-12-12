"""Privacy page navigation, denied routes and action forms against PostgreSQL."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group, Permission
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.modules import set_enabled
from desk.models import Channel, EntryKind, RequestEntry, ServiceRequest
from privacy import services
from privacy.models import PrivacyRequest, Verification
from privacy.permissions import CAPABILITY
from taxonomy.models import RequestCategory
from teams.models import TeamMembership, ensure_default_team

pytestmark = pytest.mark.django_db


def _person(name, role, *, patient=False):
    account = User.objects.create_user(name, f"{name}@example.invalid")
    account.groups.add(Group.objects.get_or_create(name=role)[0])
    if patient:
        account.user_permissions.add(Permission.objects.get(codename=CAPABILITY))
    return account


@pytest.fixture
def case():
    admin = _person("page-setup", "admin")
    worker = _person("page-worker", "client_services", patient=True)
    supervisor = _person("page-supervisor", "supervisor", patient=True)
    set_enabled(
        actor=admin, key="privacy", enabled=True, expected_revision=0, reason="Example setup."
    )
    group = RequestCategory.objects.create(
        key="privacy-requests", name="Privacy requests", preset="privacy", is_restricted=True
    )
    category = RequestCategory.objects.create(
        key="privacy-access",
        name="Access to records",
        parent=group,
        preset="privacy",
        is_restricted=True,
    )
    team = ensure_default_team()
    TeamMembership.objects.create(team=team, user=worker)
    ticket = ServiceRequest.objects.create(
        team=team,
        category=category,
        subject="Synthetic requester-specific phrase",
        channel=Channel.PHONE,
        created_by=supervisor,
    )
    return SimpleNamespace(
        admin=admin,
        worker=worker,
        supervisor=supervisor,
        team=team,
        ticket=ticket,
        today=timezone.localdate(),
    )


def _route(name, *args):
    return reverse(f"privacy:{name}", args=args)


def _response_period(case):
    return services.set_period(
        actor=case.admin,
        kind="access",
        days=11,
        expected_revision=0,
        reason="Example configuration.",
    )


def _post_register(case):
    return {
        "expected_revision": case.ticket.revision,
        "period_revision": 1,
        "received_on": case.today.isoformat(),
    }


def test_list_registration_and_private_history(client, case):
    detail = _route("request-detail", case.ticket.pk)
    register = _route("request-register", case.ticket.pk)
    client.force_login(case.worker)
    listing = client.get(_route("request-list"), {"stage": "unregistered", "q": case.ticket.number})
    assert listing.status_code == 200
    assert case.ticket.number.encode() in listing.content
    assert b"Needs registration" in listing.content
    assert b"Synthetic requester-specific phrase" not in listing.content
    assert "private" in listing.headers["Cache-Control"]
    assert b"Registration unavailable" in client.get(detail).content
    assert client.post(register, _post_register(case)).status_code == 200
    assert not PrivacyRequest.objects.exists()

    _response_period(case)
    assert client.get(register, HTTP_X_VR_FORM="1").status_code == 200
    result = client.post(register, _post_register(case), HTTP_X_VR_FORM="1")
    assert result.status_code == 204
    assert result.headers["HX-Redirect"] == detail
    assert PrivacyRequest.objects.get().due_on == case.today + timedelta(days=11)
    assert b"Awaiting decision" in client.get(detail).content

    decide = _route("request-decide", case.ticket.pk)
    assert (
        client.post(
            decide, {"expected_revision": 1, "decision": "Sent a synthetic private explanation."}
        ).status_code
        == 302
    )
    notify = _route("request-notify", case.ticket.pk)
    assert (
        client.post(
            notify, {"expected_revision": 2, "notified_on": case.today.isoformat()}
        ).status_code
        == 302
    )
    correct = _route("request-correct", case.ticket.pk)
    assert (
        client.post(
            correct,
            {
                "expected_revision": 3,
                "received_on": case.today.isoformat(),
                "decision": "Corrected synthetic decision wording.",
                "notified_on": case.today.isoformat(),
                "reason": "Clarified the outcome in the record.",
            },
        ).status_code
        == 302
    )
    record = client.get(detail)
    assert b"Corrected synthetic decision wording." in record.content
    assert b"Sent a synthetic private explanation." in record.content
    assert b"Clarified the outcome in the record." in record.content
    assert b"Notified" in record.content
    filtered = client.get(_route("request-list"), {"stage": "unregistered"})
    assert b"Sent a synthetic private explanation." not in filtered.content
    assert f'href="{detail}"'.encode() not in filtered.content


def test_stale_period_keeps_received_date_and_uses_no_new_period(client, case):
    period = _response_period(case)
    client.force_login(case.worker)
    register = _route("request-register", case.ticket.pk)
    assert client.get(register).status_code == 200
    services.set_period(
        actor=case.admin,
        kind="access",
        days=14,
        expected_revision=period.revision,
        reason="New synthetic policy.",
    )
    response = client.post(register, _post_register(case))
    assert response.status_code == 200
    assert b"The response period changed." in response.content
    assert case.today.isoformat().encode() in response.content
    assert not PrivacyRequest.objects.exists()


def test_private_checks_require_ordinary_scope_and_a_contact_on_the_ticket(client, case):
    entry = RequestEntry.objects.create(
        request=case.ticket,
        author=case.worker,
        kind=EntryKind.CONTACT,
        body="Synthetic call note.",
        contact_channel="phone",
        contact_direction="to_client",
        contact_outcome="spoke_with",
    )
    other = ServiceRequest.objects.create(
        team=case.team,
        category=case.ticket.category,
        subject="Different synthetic ticket",
        channel=Channel.PHONE,
        created_by=case.supervisor,
    )
    identity = services.add_method(actor=case.admin, kind="identity", name="Callback")
    new_identity = services.add_method(actor=case.admin, kind="identity", name="Appointment pass")
    authority = services.add_method(actor=case.admin, kind="authority", name="Confirmed on file")
    record = _route("check-record", case.ticket.pk)
    contact_form = f"{record}?contact={entry.pk}"
    payload = {
        "expected_revision": case.ticket.revision,
        "identity": identity.pk,
        "authority": authority.pk,
    }

    client.force_login(case.worker)
    assert (
        client.post(f"{_route('check-record', other.pk)}?contact={entry.pk}", payload).status_code
        == 404
    )
    result = client.post(contact_form, payload, HTTP_X_VR_FORM="1")
    assert result.status_code == 204
    assert result.headers["HX-Redirect"] == reverse("desk:request-detail", args=[case.ticket.pk])
    first = Verification.objects.get()
    assert first.contact_id == entry.pk
    corrected = _route("check-correct", case.ticket.pk, first.pk)
    assert (
        client.post(
            corrected, payload | {"identity": new_identity.pk, "reason": "Corrected the method."}
        ).status_code
        == 302
    )
    result = client.get(_route("request-detail", case.ticket.pk))
    assert b"Callback" in result.content
    assert b"Appointment pass" in result.content
    assert b"Corrected the method." in result.content
    assert b"Synthetic call note." not in result.content

    TeamMembership.objects.filter(team=case.team, user=case.worker).delete()
    assert client.get(record).status_code == 404
    assert client.post(contact_form, payload).status_code == 404
    assert Verification.objects.count() == 2


def test_setup_is_admin_only_and_module_off_hides_private_routes(client, case):
    settings_url = _route("settings")
    listing = _route("request-list")
    client.force_login(case.admin)
    settings = client.get(settings_url)
    assert settings.status_code == 200
    assert b"Not set" in settings.content
    assert f'href="{listing}"'.encode() not in settings.content
    assert client.get(listing).status_code == 403
    assert client.get(_route("request-detail", case.ticket.pk)).status_code == 403
    client.force_login(case.supervisor)
    assert client.get(settings_url).status_code == 403

    set_enabled(
        actor=case.admin,
        key="privacy",
        enabled=False,
        expected_revision=1,
        reason="Pause the example module.",
    )
    for method in (client.get, client.post, client.delete):
        assert method(listing).status_code == 404
    assert client.get(settings_url).status_code == 404
