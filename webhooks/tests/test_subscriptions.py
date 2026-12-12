"""A deployment entry alone does not authorize any notices."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections

from accounts.models import User
from core.models import AuditEvent
from inbound.services import connect
from links.models import ExternalSystem, SystemKind
from region_access.models import RegionPolicy
from webhooks import services
from webhooks.destinations import current
from webhooks.models import Event, Subscription

pytestmark = pytest.mark.django_db
URL = "https://partner.example/updates"
NEW_URL = "https://partner.example/replacement"


def receivers(url=URL, system="partner"):
    return json.dumps({"dispatch": {"system": system, "url": url}})


@pytest.fixture
def approval(settings):
    admin = User.objects.create_user("administrator", "admin@example.invalid")
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    system = ExternalSystem.objects.create(key="partner", name="Partner", kind=SystemKind.OPENBGA)
    connection = connect(actor=admin, system_id=system.pk)
    settings.WEBHOOK_DESTINATIONS = receivers()
    return dict(
        actor=admin,
        connection_id=connection.pk,
        destination="dispatch",
        events=[Event.OPENED],
        expected_revision=0,
        expected_url=URL,
        reason="  Receive new ticket numbers.  ",
    )


def test_first_approval_and_edits_have_audit_history_without_receiver_address(approval):
    assert not Subscription.objects.exists()
    sub = services.configure(**approval)
    assert sub.revision == 1 and sub.events == [Event.OPENED]
    assert sub.changed_by == approval["actor"]
    assert not sub.connection.tokens.exists()
    assert not sub.connection.clients.exists()
    changed = services.configure(
        **(approval | {"expected_revision": 1, "events": [Event.CAPA, Event.NC]})
    )
    assert changed.pk == sub.pk and changed.revision == 2
    first, second = AuditEvent.objects.filter(action="webhooks.configured")
    assert first.actor == approval["actor"] and first.reason == "Receive new ticket numbers."
    assert first.object_id == str(sub.pk) and first.before == {}
    assert first.after == second.before
    assert second.after["events"] == [Event.NC, Event.CAPA]
    assert URL not in str([first.after, second.after])


@pytest.mark.parametrize(
    "change",
    [
        {"reason": "   "},
        {"reason": "x" * 501},
        {"events": []},
        {"events": ["other"]},
        {"events": Event.OPENED},
        {"expected_revision": 1},
        {"expected_url": NEW_URL},
        {"destination": "other"},
    ],
)
def test_invalid_approval_changes_nothing(approval, change):
    with pytest.raises(ValidationError):
        services.configure(**(approval | change))
    assert not Subscription.objects.exists()
    assert not AuditEvent.objects.filter(action="webhooks.configured").exists()


def test_live_admin_and_region_rechecked_even_for_stop(approval):
    services.configure(**approval)
    stop = approval | {"expected_revision": 1, "events": []}
    policy = RegionPolicy.objects.create(is_enabled=True)
    with pytest.raises(PermissionDenied):
        services.configure(**stop)
    policy.is_enabled = False
    policy.save()
    approval["actor"].groups.clear()
    with pytest.raises(PermissionDenied):
        services.configure(**stop)
    assert Subscription.objects.get().revision == 1


def test_new_receiver_needs_explicit_approval_and_old_forms_are_stale(approval, settings):
    sub = services.configure(**approval)
    edit = approval | {"expected_revision": 1}
    with pytest.raises(ValidationError, match="Change at least"):
        services.configure(**edit)
    settings.WEBHOOK_DESTINATIONS = receivers(system="another")
    with pytest.raises(ValidationError, match="receiver changed"):
        services.configure(**edit)
    settings.WEBHOOK_DESTINATIONS = receivers(NEW_URL)
    assert not current(sub)
    with pytest.raises(ValidationError, match="receiver changed"):
        services.configure(**edit)
    new = services.configure(**(edit | {"expected_url": NEW_URL}))
    assert new.revision == 2 and new.pk == sub.pk and current(new)
    with pytest.raises(ValidationError, match="subscription changed"):
        services.configure(**(edit | {"events": []}))


@pytest.mark.parametrize("blocked", ["inactive", "kind", "account", "withdrawn"])
def test_can_stop_but_cannot_expand_unavailable_subscription(approval, settings, blocked):
    sub = services.configure(**approval)
    system = ExternalSystem.objects.filter(pk=sub.connection.system_id)
    if blocked == "inactive":
        system.update(is_active=False)
    elif blocked == "kind":
        system.update(kind=SystemKind.LIS)
    elif blocked == "account":
        User.objects.filter(pk=sub.connection.account_id).update(is_machine=False)
    else:
        settings.WEBHOOK_DESTINATIONS = "{}"
    edit = approval | {"expected_revision": 1}
    with pytest.raises(ValidationError):
        services.configure(**(edit | {"events": [Event.OPENED, Event.CLOSED]}))
    stopped = services.configure(**(edit | {"events": [], "expected_url": ""}))
    assert stopped.events == [] and stopped.url == URL and stopped.revision == 2


def test_approval_rolls_back_with_audit_failure(approval, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("Failed to save audit event")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError, match="audit"):
        services.configure(**approval)
    assert not Subscription.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_two_first_approvals_serialize_at_the_system_gate(approval):
    start = Barrier(2, timeout=10)

    def register(event):
        try:
            start.wait()
            services.configure(**(approval | {"events": [event]}))
            return True
        except ValidationError as error:
            assert "subscription changed" in str(error)
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(register, [Event.OPENED, Event.NC])) == [False, True]
    assert Subscription.objects.get().revision == 1
    assert AuditEvent.objects.filter(action="webhooks.configured").count() == 1
