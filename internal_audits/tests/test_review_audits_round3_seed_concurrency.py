"""A supervisor renames the local example class during an upgrade demonstration seed."""

import pytest
from django.db import transaction

from desk.tests.test_review_assignment_lock_order_verify3 import Session
from internal_audits import seed, services
from internal_audits.models import Audit, Finding
from internal_audits.tests import test_review_audits_round1_upgrade as upgrade
from internal_audits.tests import test_review_audits_round2_seed as local

previous_demo = upgrade.previous_demo
run_seed = upgrade.run_seed
configure_classes = local.configure_classes

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("commit_rename", [True, False], ids=["commit", "rollback"])
def test_first_audit_seed_finishes_if_a_supervisor_renames_the_selected_local_class(
    configure_classes, run_seed, sup2, monkeypatch, commit_rename
):
    configure_classes("Correction", "Suggestion")
    choose = seed._class
    editor = None

    def rename():
        with transaction.atomic():
            services.save_settings(
                actor=sup2,
                expected_revision=1,
                action_classes="Corrective action",
                other_classes="Suggestion",
                reason="Apply the revised classification list.",
            )
            transaction.set_rollback(not commit_rename)

    # Adopted (round 3 fix): the seed chooses from the list it holds, (name, rule) back.
    def select(name, classes):
        nonlocal editor
        choice = choose(name, classes)
        if editor is None and choice and choice[0] == "Correction":
            editor = Session(rename).start()
            assert editor.waiting_or_ended() in {"waiting", "ended"}
        return choice

    try:
        with monkeypatch.context() as patch:
            patch.setattr(seed, "_class", select)
            try:
                run_seed()
            finally:
                assert editor is not None
                assert editor.join() == "done", editor.error
    except KeyError:
        # A failed command should roll back the examples and allow an ordinary second run.
        assert not Audit.objects.exists()
        assert services.current_settings().action_classes == ["Corrective action"]
        run_seed()
        assert Audit.objects.count() == 4
        raise
    expected_class = "Corrective action" if commit_rename else "Correction"
    assert services.current_settings().action_classes == [expected_class]
    assert Audit.objects.count() == 4
    action_findings = Finding.objects.filter(needs_action=True)
    assert action_findings.count() == 3
    assert not action_findings.filter(respond_by=None).exists()
    assert set(action_findings.values_list("finding_class", flat=True)) <= {
        "Correction",
        "Corrective action",
    }
