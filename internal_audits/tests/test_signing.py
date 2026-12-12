"""Prepare, approve and acknowledge a specific audit revision. Synthetic data only."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from core import signing_policy, signoffs
from core.models import AuditEvent, SignOff
from internal_audits import programme_services, services
from internal_audits.tests.conftest import PASSWORD, fresh, go
from internal_audits.tests.test_pages import form_inputs, main, url
from internal_audits.tests.test_programme_services import add, write

pytestmark = pytest.mark.django_db
SUMMARY = "Synthetic checklist complete."


def test_web_report_is_the_leads_saved_revision(client, running, sup, sup2, manager):
    prepare = url("report-prepare", running.pk)
    report = url("report", running.pk)
    client.force_login(sup)
    page = client.get(prepare)
    assert client.post(prepare, {**form_inputs(page), "summary": SUMMARY}).status_code == 302
    prepared = fresh(running)
    assert services.prepared(prepared)
    assert not SignOff.objects.exists()
    assert f'href="{report}"' not in main(client.get(url("detail", running.pk)))
    with pytest.raises(ValidationError, match="did not work"):
        go(services.sign_report, sup, running, reason="The findings support the report.")
    client.force_login(sup2)
    assert client.get(prepare).status_code == 403
    page = client.get(report)
    assert SUMMARY in main(page)
    fields = {**form_inputs(page), "confirm_password": PASSWORD}
    assert client.post(report, fields).status_code == 200
    assert not SignOff.objects.exists()
    response = client.post(
        report,
        {
            **fields,
            "confirm_username": sup2.username,
            "summary": "Replacement",
            "note": "Substitution",
        },
    )
    assert response.status_code == 302
    signed = fresh(running)
    receipt = services.report_sign_off(signed)
    assert receipt.kind == "audit_report" and receipt.signed_by == sup2
    assert receipt.factors == ["username", "password"] and receipt.origin == "web"
    assert receipt.record_revision == prepared.revision
    assert signoffs.signed(receipt)["record"]["report"]["summary"] == SUMMARY
    assert signed.summary == SUMMARY and signed.reported_at == receipt.signed_at
    client.force_login(manager)
    ack = url("acknowledge", running.pk)
    details = form_inputs(client.get(ack))
    assert (
        client.post(
            ack, {**details, "confirm_username": manager.username, "confirm_password": PASSWORD}
        ).status_code
        == 302
    )
    acknowledgement = SignOff.objects.get(pk=fresh(running).acknowledgement_sign_off_id)
    assert acknowledgement.kind == "audit_acknowledgement"
    assert acknowledgement.record_revision == signed.revision
    assert acknowledgement.signed_by == manager
    assert services.signature_matches(fresh(running), acknowledgement, acknowledgement=True)
    assert not services.signature_matches(fresh(running), acknowledgement)
    body = main(client.get(url("detail", running.pk)))
    assert "meaning Acknowledged" in body and "meaning Approved" in body


def test_changes_invalidate_preparation_and_preserve_the_previous_summary(running, sup, sup2):
    with pytest.raises(ValidationError, match="prepare the report"):
        go(services.sign_report, sup2, running, reason="The findings support the report.")
    prepared = go(
        services.prepare_report,
        sup,
        running,
        summary=SUMMARY,
        reason="The team has completed its review.",
    )
    (question,) = go(
        services.add_questions,
        sup2,
        running,
        questions="Filed?",
        reason="Cover the planned checks.",
    )
    go(
        services.answer_question,
        sup,
        running,
        question=question,
        answer="conforming",
        reason="Record the outcome of the inspection.",
    )
    with pytest.raises(ValidationError, match="prepare the report"):
        go(services.sign_report, sup2, running, reason="The findings support the report.")
    with pytest.raises(ValidationError):
        go(
            services.prepare_report,
            sup,
            running,
            summary="Revised.",
            reason="",
        )
    assert fresh(running).summary == SUMMARY
    go(services.prepare_report, sup, running, summary="Revised.", reason="Extra check.")
    correction = AuditEvent.objects.get(action=services.PREPARED, reason="Extra check.")
    assert correction.before["summary"] == SUMMARY and correction.after["summary"] == "Revised."
    assert correction.after["revision"] > prepared.revision
    # The supervisor wrote a question but is not an auditor on this audit.
    with pytest.raises(ValidationError, match="did not work"):
        go(services.sign_report, sup2, running, reason="The findings support the report.")
    assert not SignOff.objects.exists()


def test_named_manager_cannot_approve_even_as_supervisor(make_audit, sup, sup2):
    audit = make_audit(manager=sup2)
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    go(
        services.prepare_report,
        sup,
        audit,
        summary=SUMMARY,
        reason="The team has completed its review.",
    )
    with pytest.raises(PermissionDenied):
        go(services.sign_report, sup2, audit, reason="The findings support the report.")


def test_policy_can_exclude_programme_editors_and_manager_who_helped_plan(
    modules_on, admin, sup, sup2, aud, plan_args
):
    settings = signing_policy.values(signing_policy.policy())
    settings["independent_kinds"].extend(["audit_acknowledgement", "audit_programme"])
    signing_policy.save_policy(
        actor=admin, new=settings, expected_revision=0, reason="Separate reviewers."
    )
    programme = write(aud)
    add(programme, sup)
    revision = fresh(programme).revision
    with pytest.raises(ValidationError, match="did not work"):
        programme_services.approve(
            actor=sup,
            programme=programme,
            expected_revision=revision,
            reason="The planned coverage is sufficient.",
        )
    programme_services.approve(
        actor=sup2,
        programme=programme,
        expected_revision=revision,
        reason="The planned coverage is sufficient.",
    )
    approval = SignOff.objects.get(kind="audit_programme")
    assert approval.record_revision == revision and approval.signed_by == sup2
    audit = services.create_audit(actor=sup, **{**plan_args, "lead": aud, "manager": sup})
    go(
        services.state_independence,
        aud,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, aud, audit, reason="The audit team is ready to begin.")
    go(
        services.prepare_report,
        aud,
        audit,
        summary=SUMMARY,
        reason="The team has completed its review.",
    )
    go(services.sign_report, sup2, audit, reason="The findings support the report.")
    with pytest.raises(ValidationError, match="report signer"):
        go(services.change_manager, sup, audit, manager=sup2, reason="Coverage.")
    with pytest.raises(ValidationError, match="did not work"):
        go(services.acknowledge, sup, audit, reason="I have reviewed the approved report.")
