"""The decision, the work and the attributed signature change together."""

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.urls import reverse

from accounts.models import SignInEvent
from core import signing_policy, signoffs
from core.models import AuditEvent, SignOff
from nonconformance import capa_selectors, capa_services
from nonconformance.models import CapaDecisionSignature, PlanApproval
from nonconformance.tests import test_capa_evidence as evidence
from nonconformance.tests import test_capa_services as work
from nonconformance.tests.conftest import PASSWORD
from nonconformance.tests.test_capa_pages import hidden_fields
from tests.signing_helpers import signing_data

ctx = work.ctx
helper = work.helper

pytestmark = pytest.mark.django_db


def test_plan_rejection_keeps_the_proposal_and_reason_outside_approval_numbering(client, ctx):
    work.to_plan_approval(ctx)
    url = reverse("nonconformance:capa-reject", args=[ctx.capa.pk])
    client.force_login(ctx.agent)
    assert client.get(url).status_code == 403
    client.force_login(ctx.lead)
    revision = work.rev(ctx)
    shown = hidden_fields(client.get(url))
    data = {**shown, **signing_data(ctx.lead, PASSWORD)}
    assert client.post(url, data).status_code == 200
    assert not CapaDecisionSignature.objects.exists()
    reason = "Include the weekend shift."
    response = client.post(url, {**data, "note": reason})
    assert response.status_code == 302
    assert not PlanApproval.objects.exists()
    [row] = capa_selectors.signed_decisions(ctx.capa)
    assert row.intact and row.action_id is None
    assert row.sign_off.meaning == "rejected" and row.revision == revision
    assert row.signed["reason"] == reason and row.signed["plan_revision"] == 1
    assert row.sign_off.origin == "web" and row.sign_off.factors == ["username", "password"]
    assert AuditEvent.objects.get(action="capa.plan_rejected").after["sign_off"] == row.sign_off_id
    work.submit(ctx)
    work.approve(ctx)
    assert PlanApproval.objects.get().number == 1
    assert reason in client.get(response.url).content.decode()


def test_action_rework_retains_each_result_and_evidence(client, ctx):
    evidence.opened(ctx)
    [file] = evidence.add_files(ctx)
    url = reverse("nonconformance:capa-action-verify", args=[ctx.capa.pk, ctx.action.pk])
    client.force_login(ctx.lead)
    ctx.lead.first_name = "Avery"
    ctx.lead.save(update_fields=["first_name"])
    for n, result in enumerate(["not_verified", "not_verified", "verified"]):
        work.finish(ctx, note=f"Attempt {n}")
        data = {
            **hidden_fields(client.get(url)),
            **signing_data(ctx.lead, PASSWORD),
            "result": result,
            "note": f"Decision {n}",
        }
        response = client.post(url, data)
        assert response.status_code == 302
        action = work.fresh(ctx.action)
        [decision, *_] = capa_selectors.signed_decisions(ctx.capa)
        assert decision.intact
        assert decision.sign_off.record_revision == data["expected_revision"]
        assert decision.sign_off.signed_at == (action.verified_at or action.returned_at)
        assert decision.signed["evidence"]["files"][0]["sha256"] == file.sha256
    rows = capa_selectors.signed_decisions(ctx.capa)
    assert [row.sign_off.meaning for row in rows] == ["verified", "rejected", "rejected"]
    assert [row.signed["action"]["done"]["note"] for row in rows] == [
        "Attempt 2",
        "Attempt 1",
        "Attempt 0",
    ]
    ctx.lead.first_name = "Changed"
    ctx.lead.save(update_fields=["first_name"])
    page = client.get(response.url).content.decode()
    assert "Avery" in page and "Rejected" in page and "Decision 0" in page
    with pytest.raises(DatabaseError), transaction.atomic():
        CapaDecisionSignature.objects.filter(pk=rows[0].pk).delete()


@pytest.mark.parametrize(
    "missing", ["confirm_username", "signing_policy_revision", "shown_digest", "shown_evidence"]
)
def test_old_or_incomplete_verification_is_logged_without_changing_the_action(client, ctx, missing):
    work.to_implementing(ctx)
    work.finish(ctx)
    url = reverse("nonconformance:capa-action-verify", args=[ctx.capa.pk, ctx.action.pk])
    client.force_login(ctx.lead)
    data = {
        **hidden_fields(client.get(url)),
        **signing_data(ctx.lead, PASSWORD),
        "result": "verified",
    }
    del data[missing]
    response = client.post(url, data)
    assert response.status_code == 200 and PASSWORD not in response.content.decode()
    assert work.fresh(ctx.action).state == "done" and not CapaDecisionSignature.objects.exists()
    assert AuditEvent.objects.filter(action="signing.refused").count() == 1
    assert SignInEvent.objects.filter(kind="signing_refused").count() == 1


def test_independence_remembers_preparation_and_evidence_after_reassignment(ctx):
    work.investigate(ctx)
    ctx.action = work.add(ctx, actor=ctx.lead)
    for owner in (ctx.lead, ctx.agent):
        capa_services.set_owner(
            actor=ctx.admin,
            capa=ctx.capa,
            expected_revision=work.rev(ctx),
            owner=owner,
            reason="Change shift cover.",
        )
    work.submit(ctx)
    with pytest.raises(ValidationError, match="did not work"):
        work.approve(ctx)
    work.approve(ctx, actor=ctx.lead2)
    evidence.add_files(ctx, actor=ctx.lead)
    work.finish(ctx)
    with pytest.raises(ValidationError, match="did not work"):
        work.verify(ctx, actor=ctx.lead)
    policy = signing_policy.policy()
    new = signing_policy.values(policy)
    new["independent_kinds"].remove("capa_verification")
    signing_policy.save_policy(
        actor=ctx.admin,
        new=new,
        expected_revision=policy.revision,
        reason="Supervisors may verify files they attached for someone else.",
    )
    work.verify(ctx, actor=ctx.lead)
    work.status(ctx, "effectiveness_check")
    work.check(ctx)
    with pytest.raises(ValidationError, match="did not work"):
        work.close(ctx, actor=ctx.lead)
    work.close(ctx)
    assert all(signoffs.intact(row) for row in SignOff.objects.all())


def test_failed_event_rolls_back_decision_signature_and_action(ctx, monkeypatch):
    work.to_implementing(ctx)
    work.finish(ctx)
    revision = work.rev(ctx)

    def fail(**kwargs):
        raise RuntimeError("Event unavailable")

    monkeypatch.setattr(capa_services, "record_event", fail)
    with pytest.raises(RuntimeError):
        work.verify(ctx)
    assert not CapaDecisionSignature.objects.exists()
    assert not SignOff.objects.filter(kind="capa_verification").exists()
    assert work.rev(ctx) == revision and work.fresh(ctx.action).state == "done"
