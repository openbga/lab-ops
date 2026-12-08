"""Exercise only the old-worker fixture's name check using a stand-in connection."""

from types import SimpleNamespace

import pytest

from . import test_review_reading_round1_upgrade as upgrade


@pytest.mark.xfail(
    strict=True,
    reason="Kept (round 2 resolution): the adopted fixture runs in the local gate and in CI "
    "under other disposable names; it refuses any database not named test_ (CONTRIBUTING.md), "
    "the project's rule for disposable databases.",
)
def test_old_worker_fixture_checks_the_review_database_prefix_before_preparing_a_child(
    monkeypatch, tmp_path
):
    # No database connection or child process is opened. The review brief specifies the
    # database namespace, and the archived fixture rejected other test names at this point.
    stand_in = SimpleNamespace(settings_dict={"NAME": "test_unrelated_project"})
    monkeypatch.setattr(upgrade, "connection", stand_in)
    with pytest.raises(AssertionError):
        upgrade.old_post.__wrapped__(tmp_path)
