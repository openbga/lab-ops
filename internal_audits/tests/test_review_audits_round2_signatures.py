"""A team rename and a report signature can each commit first."""

import pytest
from django.db import transaction

from core import signoffs
from core.models import SignOff
from desk.tests.test_review_assignment_lock_order_verify3 import Session
from internal_audits import services
from internal_audits.tests.conftest import PASSWORD, fresh, go, prepare_and_sign
from internal_audits.tests.test_pages import form_inputs, url
from nonconformance.signing import SIGNED_CHANGED
from teams.services import update_team

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("stage", ["report", "acknowledge"])
@pytest.mark.parametrize("first", ["signature", "rename"])
def test_team_name_in_the_signature_follows_commit_order(
    client, make_audit, manager, sup, sup2, team, admin, stage, first
):
    audit = make_audit()
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    audit = go(services.start, sup, audit, reason="The audit team is ready to begin.")
    if stage == "acknowledge":
        audit = prepare_and_sign(sup, audit, summary="Receiving review complete.")
    else:
        audit = go(
            services.prepare_report,
            sup,
            audit,
            summary="Receiving review complete.",
            reason="The team has completed its review.",
        )
    actor = sup2 if stage == "report" else manager
    client.force_login(actor)
    address = url(stage, audit.pk)
    shown = form_inputs(client.get(address))
    before = SignOff.objects.count()
    new_name = "Receiving and intake"

    def rename():
        return update_team(
            actor=admin,
            team_id=team.pk,
            expected_revision=team.revision,
            name=new_name,
            reason="Combined intake groups.",
        )

    def sign():
        args = {
            "actor": actor,
            "audit": audit,
            "expected_revision": int(shown["expected_revision"]),
            "shown_digest": shown["shown_digest"],
            "password_hash": actor.password,
        }
        if stage == "report":
            return services.sign_report(**args, reason="The findings support the report.")
        return services.acknowledge(**args, reason="I have reviewed the approved report.")

    if first == "signature":
        with transaction.atomic():
            sign()
            worker = Session(rename).start()
            waited = worker.waiting_or_ended()
        assert worker.join() == "done", worker.error
        expected_name = team.name
    else:
        with transaction.atomic():
            rename()
            worker = Session(sign).start()
            waited = worker.waiting_or_ended()
        assert worker.join() == "refused", worker.error
        assert worker.error.messages == [SIGNED_CHANGED]
        assert SignOff.objects.count() == before
        refreshed = form_inputs(client.get(address))
        assert refreshed["shown_digest"] != shown["shown_digest"]
        data = {**refreshed, "confirm_username": actor.username, "confirm_password": PASSWORD}
        assert client.post(address, data).status_code == 302
        expected_name = new_name

    assert waited == "waiting"
    assert fresh(team).name == new_name
    signed_audit = fresh(audit)
    sign_off_id = (
        signed_audit.report_sign_off_id
        if stage == "report"
        else signed_audit.acknowledgement_sign_off_id
    )
    signature = SignOff.objects.get(pk=sign_off_id)
    assert signoffs.intact(signature)
    assert signoffs.signed(signature)["record"]["audit"]["team"]["team_name"] == expected_name
    if stage == "acknowledge":
        original = services.report_sign_off(signed_audit)
        assert signoffs.signed(original)["record"]["audit"]["team"]["team_name"] == team.name
