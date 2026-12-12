"""A named review binds one immutable plan and the history the approver saw."""

import json
from datetime import timedelta

import pytest
from allauth.core.context import request_context
from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import AccountSession, SignInFactor
from accounts.sessions import SESSION_KEY
from core import history, signing, signing_policy, signoffs
from core.models import AuditEvent, LabModule, RecordRevision, SignOff
from core.modules import ModuleOff
from documents import services as documents
from documents.changes import services
from documents.changes import signing as approvals
from documents.changes.models import ChangeState

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db


@pytest.fixture
def proposal(module_on, lead, admin, team):
    LabModule.objects.create(key="training", is_enabled=True)
    guide = documents.create_document(
        actor=lead,
        number="DESK-1",
        title="Callback rota",
        doc_type="procedure",
        owner_team=team,
    )
    today = documents.laboratory_today()
    return {
        "title": "Move the callback window",
        "description": "Return calls before the evening handover.",
        "rationale": "The main desk is moving.",
        "impact": "The morning team will take late calls.",
        "approver": admin,
        "effective_on": today,
        "deviation": True,
        "justification": "The reception desk closes early during the move.",
        "scope_limit": "Main desk only",
        "ends_on": today + timedelta(days=10),
        "documents": [guide],
        "training_topics": ["Callback handover", "Evening rota"],
    }


@pytest.fixture
def draft(lead, proposal):
    return services.create(actor=lead, **proposal)


def _submission(draft, actor):
    return {
        "change": draft,
        "actor": actor,
        "expected_revision": draft.revision,
        "shown_digest": approvals.preview(draft, actor)["digest"],
        "request_ref": "example-request",
        "proof": None,
        "reason": "Checked the temporary rota with the desk team.",
    }


def test_signer_reviews_exact_proposal_and_snapshots(draft, proposal, admin, lead, team):
    displayed = approvals.preview(draft, admin)
    assert displayed["eligible"] and not displayed["independent"]
    assert displayed["facts"] == {
        "number": draft.number,
        "plan_number": 1,
        "title": proposal["title"],
        "description": proposal["description"],
        "rationale": proposal["rationale"],
        "impact": proposal["impact"],
        "approver_id": admin.pk,
        "deviation": True,
        "justification": proposal["justification"],
        "scope_limit": proposal["scope_limit"],
        "effective_on": proposal["effective_on"].isoformat(),
        "ends_on": proposal["ends_on"].isoformat(),
        "documents": [{"number": "DESK-1", "title": "Callback rota"}],
        "training_topics": proposal["training_topics"],
    }
    approved = approvals.approve(**_submission(draft, admin))
    receipt = approved.approval
    assert approved.state == ChangeState.APPROVED and approved.revision == 2
    assert receipt.record_id == draft.pk and receipt.record_type == "documents.changerecord"
    assert receipt.record_revision == 1 and receipt.kind == "change_approval"
    assert receipt.signed_by_id == admin.pk and receipt.request_ref == "example-request"
    assert signoffs.signed(receipt)["record"] == displayed["facts"]
    assert approvals.preview(draft, admin) is None
    assert approvals.intact(approved)
    guide = proposal["documents"][0]
    documents.edit_document(
        actor=lead,
        document=guide,
        title="Reception rota",
        owner_team=team,
        expected_revision=guide.revision,
        reason="Use the current desk name.",
    )
    admin.first_name = "Taylor"
    admin.save(update_fields=["first_name"])
    approved.refresh_from_db()
    assert approvals.intact(approved)

    # Even a well-formed signature with a matching checksum must refer to this plan.
    receipt = approved.approval
    altered = signoffs.signed(receipt)
    altered["record"]["plan_number"] = True
    receipt.content = json.dumps(altered)
    receipt.checksum = signoffs.checksum_of(receipt.content)
    assert signoffs.intact(receipt)
    assert not approvals.intact(approved)


def test_named_reviewer_and_current_access_required(draft, admin, lead, tech, portal, module_on):
    submission = _submission(draft, admin)
    for actor in (lead, tech, portal):
        assert approvals.preview(draft, actor) is None
        with pytest.raises(PermissionDenied):
            approvals.approve(**(submission | {"actor": actor}))
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    with pytest.raises(ModuleOff):
        approvals.approve(**submission)
    module_on.is_enabled = True
    module_on.save(update_fields=["is_enabled"])
    admin.groups.clear()
    assert approvals.preview(draft, admin) is None
    with pytest.raises(PermissionDenied):
        approvals.approve(**submission)
    assert not SignOff.objects.exists()


def test_latest_plan_and_signer_name_checked_again(draft, proposal, lead, admin):
    first = _submission(draft, admin)
    changed = services.edit(
        actor=lead,
        change=draft,
        expected_revision=1,
        reason="Limit the exception to the morning team.",
        **(proposal | {"scope_limit": "Morning team only"}),
    )
    with pytest.raises(ValidationError):
        approvals.approve(**first)
    with pytest.raises(ValidationError, match="Review the approval"):
        approvals.approve(**(first | {"expected_revision": changed.revision}))
    second = _submission(changed, admin)
    admin.first_name = "Taylor"
    admin.save(update_fields=["first_name"])
    with pytest.raises(ValidationError, match="Review the approval"):
        approvals.approve(**second)
    third = _submission(changed, admin)
    admin.groups.set(lead.groups.all())
    with pytest.raises(ValidationError, match="Review the approval"):
        approvals.approve(**third)
    assert not SignOff.objects.exists()
    approved = approvals.approve(**_submission(changed, admin))
    assert approved.approval.signer_roles == "Supervisor"
    assert approvals.intact(approved)
    with pytest.raises(ValidationError, match="draft"):
        approvals.approve(**(second | {"expected_revision": approved.revision}))
    assert SignOff.objects.count() == 1


@pytest.mark.parametrize("author", ["creator", "earlier_editor"])
def test_independence_includes_superseded_authors(proposal, lead, admin, make_user, author):
    other = make_user("desk-manager", "supervisor")
    first, second = (admin, other) if author == "creator" else (other, admin)
    change = services.create(actor=first, **proposal)
    for editor, title in ((second, "Temporary rota"), (lead, "Revised callback rota")):
        change = services.edit(
            actor=editor,
            change=change,
            expected_revision=change.revision,
            reason="Identify the temporary coverage.",
            **(proposal | {"title": title}),
        )
    submission = _submission(change, admin)
    policy = signing_policy.values(signing_policy.policy())
    policy["independent_kinds"].append(approvals.KIND)
    signing_policy.save_policy(
        actor=admin, expected_revision=0, new=policy, reason="Separate writing from review."
    )
    shown = approvals.preview(change, admin)
    assert shown["independent"] and not shown["eligible"]
    with pytest.raises(ValidationError, match="did not work"):
        approvals.approve(**submission)
    assert not SignOff.objects.exists()
    independent = make_user("desk-reviewer", "supervisor")
    change = services.edit(
        actor=lead,
        change=change,
        expected_revision=change.revision,
        reason="Assign a reviewer who did not prepare the plan.",
        **(proposal | {"approver": independent}),
    )
    approved = approvals.approve(**_submission(change, independent))
    assert approvals.intact(approved) and approved.approval.policy_revision == 1


def test_missing_revision_rolls_back_the_entire_approval(draft, admin, monkeypatch):
    def fail(**values):
        raise RuntimeError("History unavailable")

    monkeypatch.setattr(RecordRevision.objects, "create", fail)
    with pytest.raises(RuntimeError, match="History unavailable"):
        approvals.approve(**_submission(draft, admin))
    draft.refresh_from_db()
    assert draft.state == ChangeState.DRAFT and draft.approval_id is None
    assert not AuditEvent.objects.filter(action="documents.change_approved").exists()
    assert not SignOff.objects.exists()


@pytest.mark.parametrize("scenario", ["no_proof", "old_boundary", "current"])
def test_web_approval_needs_fresh_credentials_and_reviewed_history(draft, admin, rf, scenario):
    session = AccountSession.objects.create(user=admin, factor=SignInFactor.CODE)
    request = rf.post("/")
    request.user = admin
    request.session = {SESSION_KEY: str(session.pk)}
    submission = _submission(draft, admin)
    boundary = history.read_history(admin, "change_control", draft.pk).boundary
    with request_context(request):
        if scenario != "no_proof":
            proof, error = signing.check_factors(
                request,
                kind=approvals.KIND,
                revision=0,
                username=admin.username,
                password=PASSWORD,
                code="",
                history_boundary="stale" if scenario == "old_boundary" else boundary,
            )
            assert not error
            submission["proof"] = proof
        if scenario == "current":
            approved = approvals.approve(**submission)
            assert approvals.intact(approved)
            assert approved.approval.factors == ["username", "password"]
            assert approved.approval.session_factor == SignInFactor.CODE
            assert PASSWORD not in approved.approval.content
        else:
            with pytest.raises(ValidationError, match="history|signing details"):
                approvals.approve(**submission)
            assert AuditEvent.objects.filter(action=signing.REFUSED, actor=admin).count() == 1
            assert not SignOff.objects.exists()
