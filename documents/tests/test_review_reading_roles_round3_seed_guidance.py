"""The architecture guide's description of role grants from the demonstration seed."""

import pytest
from django.db import connection
from django.db.models.signals import m2m_changed

from accounts.acting import ACCESS_GATE, INT4
from accounts.models import User
from accounts.setup import setup_lab
from audit_review.seed import UNUSED_USERNAME
from core.management.commands.seed_demo import DEMO_LAB_NAME
from core.models import Lab
from tests.test_review_controlled_documents import document_demo_commands as document_demo_commands

from .test_review_reading_roles_round2_signals import holds_audience


@pytest.mark.django_db(transaction=True)
def test_architecture_describes_seed_grants_in_an_initialized_demo(
    make_user, document_demo_commands, settings
):
    owner = make_user("early-demo-owner")
    setup_lab(lab_name=DEMO_LAB_NAME, username=owner.username)
    lab = Lab.objects.get()
    technicians = {"demo_technical", UNUSED_USERNAME}
    assert not User.objects.filter(username__in=technicians).exists()
    grants = []

    def observe_grant(sender, instance, action, **kwargs):
        if action == "pre_add" and isinstance(instance, User) and instance.username in technicians:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT EXISTS (SELECT FROM pg_locks WHERE pid = pg_backend_pid() "
                    "AND locktype = 'advisory' AND classid = %s AND objid = %s "
                    "AND objsubid = 2 AND granted)",
                    [ACCESS_GATE, instance.pk % INT4],
                )
                account_gate = cursor.fetchone()[0]
            grants.append((instance.username, account_gate, holds_audience()))

    memberships = User.groups.through
    m2m_changed.connect(observe_grant, sender=memberships)
    try:
        document_demo_commands("seed_demo")
    finally:
        m2m_changed.disconnect(observe_grant, sender=memberships)

    assert Lab.objects.get().pk == lab.pk
    assert User.objects.filter(pk=owner.pk, username=owner.username).exists()
    members = User.objects.filter(username__in=technicians, groups__name="technical")
    assert set(members.values_list("username", flat=True)) == technicians
    assert {name for name, _, _ in grants} == technicians
    assert all(reading_lock for _, _, reading_lock in grants)
    architecture = " ".join((settings.BASE_DIR / "docs/architecture.md").read_text().split())
    restriction = "which only the demonstration seeds on an empty database and code run by hand use"
    ungated = [name for name, account_gate, _ in grants if not account_gate]
    assert not ungated or restriction not in architecture, (
        f"seed_demo granted technical to {ungated} in an initialized demonstration laboratory "
        "without holding the account gate. The guide limits this seed path to an empty database."
    )
