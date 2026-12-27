"""`reset_demo`: a public demonstration returns to the seed's state, and nothing else is erased."""

from unittest.mock import patch

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.management import call_command
from django.core.management.base import CommandError

from accounts.models import User
from clients.models import Client, ClientContact
from core import modules
from core.announcements import announcements_for, save_announcement, withdraw_announcement
from core.models import Announcement, AuditEvent, Lab
from inventory import services as inventory
from inventory.models import Lot, Movement
from jobs.actor import system_account_id
from training.models import Review, TrainingRevision

pytestmark = pytest.mark.django_db

SHARED = "synthetic-test-password-only"
ADMIN_ONLY = "separate-admin-password-only"


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", ADMIN_ONLY)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    call_command("seed_demo", announce_accounts=True, verbosity=0)


def state():
    # The opening checklist creates the scheduled account. Its login is randomized
    # independently on every reset, so compare its identity and access separately.
    scheduled = User.objects.get(pk=system_account_id())
    return {
        "lab": list(Lab.objects.values_list("name", flat=True)),
        "accounts": sorted(
            User.objects.exclude(pk=scheduled.pk).values_list("username", "credentials_locked")
        ),
        "scheduled": (
            scheduled.get_full_name(),
            scheduled.is_active,
            scheduled.has_usable_password(),
            scheduled.credentials_locked,
        ),
        "clients": sorted(Client.objects.values_list("account_number", "name", "is_active")),
        "contacts": ClientContact.objects.count(),
        "audit": sorted(AuditEvent.objects.values_list("action", flat=True)),
        "announcements": list(Announcement.objects.values_list("title", "withdrawn_at")),
        "inventory_enabled": modules.is_enabled("inventory"),
        "inventory": sorted(
            Movement.objects.values_list("lot__number", "revision", "kind", "balance")
        ),
        "training_enabled": modules.is_enabled("training"),
        "training": sorted(TrainingRevision.objects.values_list("topic", "number")),
        "training_reviews": sorted(
            Review.objects.values_list("revision__topic", "reviewer__username")
        ),
    }


def reset(**options):
    call_command("reset_demo", interactive=False, announce_accounts=True, verbosity=0, **options)


def test_reset_returns_a_used_demo_to_the_seed_state(demo):
    seeded = state()
    assert seeded["contacts"] and seeded["audit"]  # history the row triggers protect
    assert seeded["training_enabled"] and len(seeded["training"]) == 2
    assert seeded["inventory_enabled"] and seeded["inventory"]
    assert len(seeded["training_reviews"]) == 1

    # A day of visitors: a changed password, a stray account, announcements withdrawn and added.
    technician = User.objects.get(username="demo_technical")
    technician.set_password("changed-by-a-visitor")
    technician.save()
    Client.objects.create(name="Example Visitor Clinic", account_number="VISIT")
    User.objects.create_user("visitor", "visitor@example.invalid", "left-behind-password")
    admin = User.objects.get(username="demo_admin")
    lot = Lot.objects.get(number="GL-042")
    supervisor = User.objects.get(username="demo_supervisor")
    inventory.issue_stock(
        actor=supervisor,
        lot_id=lot.pk,
        revision=lot.revision,
        quantity=2,
        reason="Restock the sample receiving desk.",
    )
    assert inventory.annotated_items(supervisor).get(pk=lot.item_id).low
    modules.set_enabled(
        actor=admin,
        key="training",
        enabled=False,
        expected_revision=1,
        reason="Pause the synthetic training register.",
    )
    withdraw_announcement(actor=admin, pk=Announcement.objects.get(title="Demo accounts").pk)
    save_announcement(
        actor=admin, instance=Announcement(title="Left behind", body="x", show_on_sign_in=True)
    )

    reset()
    assert state() == seeded
    assert User.objects.get(username="demo_technical").check_password(SHARED)
    assert User.objects.get(username="demo_admin").check_password(ADMIN_ONLY)
    assert [a.title for a in announcements_for(AnonymousUser())] == [
        "Demo accounts",
        "Free hosting for small labs",
    ]
    assert Client.objects.order_by("pk").first().pk == 1  # identity columns restart too


def test_reset_is_refused_outside_an_opted_in_demonstration(demo, monkeypatch):
    seeded = state()

    monkeypatch.setenv("ALLOW_DEMO_RESET", "false")
    with pytest.raises(CommandError, match="ALLOW_DEMO_RESET"):
        reset()
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")

    with patch("builtins.input", return_value="yes"), pytest.raises(CommandError, match="cancel"):
        call_command("reset_demo", announce_accounts=True, verbosity=0)

    # A failed seed rolls the erase back: the demonstration stays as it was.
    monkeypatch.setenv("DEMO_PASSWORD", "too-short")
    with pytest.raises(CommandError, match="DEMO_PASSWORD"):
        reset()
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    assert state() == seeded

    with patch("django.db.migrations.executor.MigrationExecutor.migration_plan", return_value=[1]):
        with pytest.raises(CommandError, match="migrations the database lacks"):
            reset()

    Lab.objects.update(name="Riverbend Example Laboratory")
    with pytest.raises(CommandError, match="Riverbend Example Laboratory"):
        reset()
    Lab.objects.all().delete()
    with pytest.raises(CommandError, match="no demonstration laboratory"):
        reset()
    remaining = state()
    assert remaining["accounts"] == seeded["accounts"]
    assert remaining["scheduled"] == seeded["scheduled"]
    assert remaining["audit"] == seeded["audit"]
