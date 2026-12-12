"""The repeated report and acknowledgement readings promised in docs/architecture.md."""

import pytest

from desk.tests.test_review_assignment_lock_order_verify3 import Session
from internal_audits import services
from internal_audits.tests.conftest import fresh, go, prepare_and_sign
from teams import services as team_services

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("stage", ["report", "acknowledgement"])
@pytest.mark.parametrize("renamed", ["manager", "team", "auditor"])
def test_second_read_of_signing_facts_reflects_committed_directory_name(
    make_audit, sup, aud, manager, team, admin, stage, renamed
):
    audit = make_audit(auditors=[aud])
    for auditor in (sup, aud):
        go(
            services.state_independence,
            auditor,
            audit,
            reason="The work selected is outside my responsibilities.",
        )
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    if stage == "acknowledgement":
        prepare_and_sign(sup, audit, summary="Review complete.")
    subject = fresh(audit)

    def read(subject):
        if stage == "report":
            facts = services.report_facts(subject)
        else:
            facts = services.acknowledgement_facts(subject, services.report_sign_off(subject))
        if renamed == "manager":
            return facts["audit"]["manager"]["name"]
        if renamed == "team":
            return facts["audit"]["team"]["team_name"]
        return next(
            row["person"]["name"] for row in facts["auditors"] if row["person"]["id"] == aud.pk
        )

    updated = f"New {renamed} name"

    def rename():
        if renamed == "team":
            team_services.update_team(
                actor=admin,
                team_id=team.pk,
                expected_revision=team.revision,
                name=updated,
                reason="New department name.",
            )
        else:
            person = fresh(manager if renamed == "manager" else aud)
            person.first_name = updated
            person.save(update_fields=["first_name"])

    first = read(subject)
    assert first != updated
    directory_save = Session(rename).start()
    assert directory_save.join() == "done", directory_save.error
    assert read(fresh(subject)) == updated  # the independent directory change committed
    assert read(subject) == updated, f"Second {stage} reading still uses the old {renamed} name"
