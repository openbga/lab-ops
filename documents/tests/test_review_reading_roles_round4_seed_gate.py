"""Check the two descriptions of the account gate against actual demonstration role grants."""

import pytest
from django.db import connection
from django.db.models.signals import m2m_changed

from accounts.acting import ACCESS_GATE, INT4
from accounts.models import User
from audit_review.seed import UNUSED_USERNAME
from tests.test_review_controlled_documents import document_demo_commands as document_demo_commands

from . import test_review_reading_roles_round2_signals as signals


@pytest.mark.django_db(transaction=True)
def test_seed_gate_wording_matches_role_grants(document_demo_commands, settings):
    recipients = {"demo_technical", UNUSED_USERNAME}
    assert not User.objects.filter(username__in=recipients).exists()
    modes = {}

    def observe(sender, instance, action, reverse, pk_set, **kwargs):
        if action != "pre_add" or reverse or not pk_set or instance.username not in recipients:
            return
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT mode FROM pg_locks WHERE pid = pg_backend_pid() "
                "AND locktype = 'advisory' AND classid = %s AND objid = %s "
                "AND objsubid = 2 AND granted ORDER BY mode",
                [ACCESS_GATE, instance.pk % INT4],
            )
            modes[instance.username] = [mode for (mode,) in cursor.fetchall()]

    sender = User.groups.through
    m2m_changed.connect(observe, sender=sender)
    try:
        document_demo_commands("seed_demo")
    finally:
        m2m_changed.disconnect(observe, sender=sender)

    members = User.objects.filter(username__in=recipients, groups__name="technical")
    assert set(members.values_list("username", flat=True)) == recipients
    assert set(modes) == recipients
    guide = " ".join((settings.BASE_DIR / "docs/architecture.md").read_text().split())
    setup_test = signals.test_setup_reports_only_roles_it_added_when_another_grant_commits_first
    (reason,) = [m.kwargs["reason"] for m in setup_test.pytestmark if m.name == "xfail"]
    claims = []
    if "the demonstration seed takes none" in guide:
        claims.append("architecture guide")
    if "a path that takes no gate (the demonstration seed," in reason:
        claims.append("strict xfail reason")
    assert not claims or not any(modes.values()), (
        f"{', '.join(claims)} describe the seed as ungated. "
        f"Recipient access gates at the role grants: {modes}"
    )
