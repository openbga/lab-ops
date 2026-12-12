"""Signed staff decisions share the sequential runtime and its ticket lock."""

# ruff: noqa: F811 - shared request form fixtures
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from allauth.core.context import request_context
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, connections, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import RequestFactory

from accounts.models import AccountSession, SignInFactor
from accounts.sessions import SESSION_KEY
from approvals import signing, workflow
from approvals.models import End, Step
from approvals.tests.test_runtime import correct, details, states, step, threshold, waiting
from core import signing as checks
from core import signoffs
from core.models import AuditEvent, SigningPolicy, SignOff
from request_forms.models import RequestTemplate
from request_forms.tests.conftest import (  # noqa: F401
    PASSWORD,
    PATIENT_SENTINEL,
    admin,
    agent,
    catalog,
    clinic,
    group,
    logistics,
    make_user,
    pickup,
    pickup_category,
    portal_user,
)
from request_forms.tests.test_values import current, portal_raise, staff_raise

pytestmark = pytest.mark.django_db


def decision(ticket, actor):
    attempt = waiting(ticket)
    return {
        **details(ticket, actor, attempt),
        "outcome": "approved",
        "shown_digest": signing.preview(actor, attempt).boundary,
        "proof": None,
    }


def test_pinned_decision_binds_only_the_presented_answers(pickup, portal_user, admin, agent):
    first = step(pickup, 1, admin, require_signature=True)
    second = step(pickup, 2, agent)
    ticket = portal_raise(portal_user, pickup, {"count": 2, "patient": PATIENT_SENTINEL})
    correct(ticket, agent, courier="Courier to depot")
    ask = waiting(ticket)
    rows = current(ticket)
    first.require_signature = False
    first.name = "A different review"
    first.revision += 1
    first.save()
    second.require_signature = True
    second.save()
    assert ask.slot.require_signature
    preview = signing.preview(admin, ask)
    assert preview.has_withheld and preview.answers == (
        ("Number of coolers", ("2",)),
        ("Courier", ("Courier to depot",)),
    )
    with pytest.raises(ValidationError, match="signature"):
        workflow.decide(**details(ticket, admin), outcome="approved")
    reason = "Reschedule the collection"
    revision = ticket.revision
    ticket = workflow.sign_decision(
        **details(ticket, admin),
        outcome="changes",
        reason=reason,
        reply="New date agreed.",
        shown_digest=preview.boundary,
        proof=None,
    )
    assert states(ticket) == ["changes", "waiting"]
    end = ask.end
    signature = end.sign_off
    assert signing.intact(end)
    assert signature.meaning == "approved"
    assert signature.record_revision == revision == end.ticket_revision - 1
    assert signature.record_type == "approvals.attempt" and signature.record_id == ask.pk
    assert signature.version == 2 and signature.kind == "ticket_approval"
    facts = signoffs.signed(signature)["record"]
    assert facts["step_revision"] == 1 and facts["name"] == "Review 1"
    assert facts["instructions"] == ask.slot.instructions
    assert facts["outcome"] == "changes" and facts["answer_ids"] == end.answer_ids
    assert signing.shown_ids(end) == (rows["count"].pk, rows["courier"].pk)
    assert rows["patient"].pk in end.answer_ids
    for text in (
        PATIENT_SENTINEL,
        "Courier to depot",
        "Updated shipping instructions.",
        reason,
        "New date agreed.",
        preview.boundary,
    ):
        assert text not in signature.content
    event = AuditEvent.objects.get(action="request.approval.decided")
    assert event.after["sign_off_id"] == signature.pk
    assert ticket.entries.filter(body="New date agreed.").exists()
    correct(ticket, agent, count=4)
    pickup.fields.filter(key="courier").update(holds_patient_information=True)
    assert signing.intact(end)
    with pytest.raises(ValidationError, match="signature"):
        workflow.sign_decision(**decision(ticket, agent))
    workflow.decide(**details(ticket, agent), outcome="approved")
    assert End.objects.filter(sign_off=None).count() == 1
    assert SignOff.objects.count() == 1


def test_repeated_ask_has_a_new_signature_and_preserves_rejection(pickup, agent, admin):
    step(pickup, 1, admin, require_signature=True)
    ticket = staff_raise(agent, pickup, {"count": 1})
    original = waiting(ticket)
    ticket = workflow.sign_decision(
        **{**decision(ticket, admin), "outcome": "declined", "reason": "Insufficient capacity"}
    )
    assert original.end.sign_off.meaning == "rejected"
    ticket = workflow.ask_again(**details(ticket, admin, original), reason="Capacity restored")
    second = waiting(ticket)
    workflow.sign_decision(**decision(ticket, admin))
    assert signing.intact(original.end) and signing.intact(second.end)
    assert original.end.sign_off_id != second.end.sign_off_id
    assert second.end.sign_off.meaning == "approved"
    assert SignOff.objects.count() == 2


def test_superseded_and_withdrawn_asks_remain_unsigned(pickup, agent, admin):
    step(pickup, 1, admin, require_signature=True, conditions=threshold(pickup))
    ticket = staff_raise(agent, pickup, {"count": 4})
    correct(ticket, agent, count=1)
    correct(ticket, agent, count=4)
    workflow.withdraw(**details(ticket, admin), reason="Cancelled")
    assert list(End.objects.order_by("pk").values_list("outcome", "sign_off_id")) == [
        ("superseded", None),
        ("withdrawn", None),
    ]
    assert not SignOff.objects.exists()


def test_boundary_holds_actor_visibility_and_current_rows(pickup, portal_user, agent, admin):
    step(pickup, 1, admin, agent, require_signature=True)
    ticket = portal_raise(portal_user, pickup, {"count": 1, "handling": "Frozen"})
    old = decision(ticket, admin)
    with pytest.raises(ValidationError, match="current answers"):
        workflow.sign_decision(**{**old, "actor": agent})
    pickup.fields.filter(key="handling").update(holds_patient_information=True)
    with pytest.raises(ValidationError, match="current answers"):
        workflow.sign_decision(**old)
    hidden = decision(ticket, admin)
    correct(ticket, agent, count=2)
    with pytest.raises(ValidationError):
        workflow.sign_decision(**hidden)
    with pytest.raises(ValidationError, match="current answers"):
        workflow.sign_decision(**{**hidden, "expected_revision": ticket.revision})
    assert not SignOff.objects.exists()
    workflow.sign_decision(**decision(ticket, admin))
    pickup.fields.filter(key="handling").update(holds_patient_information=False)
    assert signing.shown_ids(End.objects.get()) == (current(ticket)["count"].pk,)


def test_commit_rechecks_assignment_account_and_staff_status(
    pickup,
    portal_user,
    agent,
    admin,
    logistics,
):
    from teams.models import TeamMembership

    membership = TeamMembership.objects.create(user=agent, team=logistics)
    step(pickup, 1, team=logistics, require_signature=True)
    ticket = portal_raise(portal_user, pickup, {"count": 1})
    data = decision(ticket, agent)
    membership.delete()
    for actor in (agent, admin, portal_user):
        with pytest.raises(PermissionDenied):
            workflow.sign_decision(**{**data, "actor": actor})
    TeamMembership.objects.create(user=agent, team=logistics)
    agent.is_active = False
    agent.save()
    with pytest.raises(PermissionDenied):
        workflow.sign_decision(**data)
    assert not SignOff.objects.exists() and not End.objects.exists()


def test_independence_includes_raiser_and_even_superseded_contributions(
    pickup,
    agent,
    admin,
    clinic,
    make_user,
):
    reviewer = make_user("reviewer", "technical")
    step(pickup, 1, agent, admin, reviewer, require_signature=True)
    ticket = staff_raise(agent, pickup, {"count": 1}, client=clinic)
    correct(ticket, admin, count=2)
    correct(ticket, agent, count=3)
    SigningPolicy.objects.create(pk=1, independent_kinds=[signing.KIND])
    for user in (agent, admin):
        with pytest.raises(ValidationError, match="did not work"):
            workflow.sign_decision(**decision(ticket, user))
    workflow.sign_decision(**decision(ticket, reviewer))
    assert SignOff.objects.get().signed_by == reviewer


def test_web_proof_is_for_this_preview_and_rolls_back_with_hooks(
    pickup,
    agent,
    admin,
    monkeypatch,
):
    step(pickup, 1, admin, require_signature=True)
    ticket = staff_raise(agent, pickup, {"count": 1})
    other = staff_raise(agent, pickup, {"count": 1})
    data = decision(ticket, admin)
    session = AccountSession.objects.create(user=admin, factor=SignInFactor.PASSWORD)
    request = RequestFactory().post("/sign/")
    request.user = admin
    request.session = {SESSION_KEY: str(session.pk)}

    def proof(boundary):
        result, error = checks.check_factors(
            request,
            kind=signing.KIND,
            username=admin.username,
            password=PASSWORD,
            code="",
            revision=0,
            history_boundary=boundary,
        )
        assert error is None
        return result

    def reject(*args, **kwargs):
        assert signing.intact(End.objects.get())
        raise ValidationError("Routing failed")

    with request_context(request):
        with pytest.raises(ValidationError, match="signing details"):
            workflow.sign_decision(**data)
        data["proof"] = proof(decision(other, admin)["shown_digest"])
        with pytest.raises(ValidationError, match="current answers"):
            workflow.sign_decision(**data)
        assert request._signing_proof is None
        with monkeypatch.context() as patch:
            patch.setattr(workflow.actions, "approval_decided", reject)
            data["proof"] = proof(data["shown_digest"])
            with pytest.raises(ValidationError, match="Routing failed"):
                workflow.sign_decision(**data)
        with pytest.raises(ValidationError, match="account or session"):
            workflow.sign_decision(**data)
    assert not SignOff.objects.exists() and not End.objects.exists()
    assert not AuditEvent.objects.filter(action="request.approval.decided").exists()
    assert AuditEvent.objects.filter(action=checks.REFUSED).exists()
    assert states(ticket) == ["waiting"]


def test_link_requires_matching_immutable_facts(pickup, agent, admin):
    step(pickup, 1, admin, require_signature=True)
    ticket = staff_raise(agent, pickup, {"count": 1})
    workflow.sign_decision(**decision(ticket, admin))
    end = End.objects.get()
    original = signoffs.signed(end.sign_off)
    for key, value in [
        ("ticket_id", ticket.pk + 1),
        ("attempt_id", False),
        ("position", True),
        ("outcome", "changes"),
        ("reason_digest", ""),
        ("answer_ids", []),
        ("shown_ids", ["1"]),
        ("display_digest", "invalid"),
    ]:
        changed = {**original, "record": {**original["record"], key: value}}
        end.sign_off.content = json.dumps(changed)
        end.sign_off.checksum = signoffs.checksum_of(end.sign_off.content)
        assert signoffs.intact(end.sign_off)
        assert not signing.intact(end) and signing.shown_ids(end) is None


def test_database_refuses_omitted_and_mislinked_signatures(pickup, agent, admin):
    configured = step(pickup, 1, admin, require_signature=True)
    with pytest.raises(IntegrityError), transaction.atomic():
        Step.objects.filter(pk=configured.pk).update(client_approval=True)
    ticket = staff_raise(agent, pickup, {"count": 1})
    attempt = waiting(ticket)
    options = dict(
        attempt=attempt,
        actor=admin,
        ticket_revision=ticket.revision + 1,
        outcome="approved",
        answer_ids=[],
    )
    with pytest.raises(IntegrityError, match="matching approval"), transaction.atomic():
        End.objects.create(**options)
    other = staff_raise(agent, pickup, {"count": 1})
    workflow.sign_decision(**decision(other, admin))
    signature = SignOff.objects.get()
    # Both errors must come from the insert guard before the uniqueness check.
    for change in ({}, {"outcome": "withdrawn", "reason": "Cancelled"}):
        with pytest.raises(IntegrityError, match="signature"), transaction.atomic():
            End.objects.create(**{**options, **change}, sign_off=signature)
    with pytest.raises(IntegrityError, match="matching approval"), transaction.atomic():
        End.objects.create(**options, received_from="Office", received_via="Phone")
    assert states(ticket) == ["waiting"]


@pytest.mark.django_db(transaction=True)
def test_template_edit_refused_without_wait_and_competing_signers_commit_once(
    pickup,
    portal_user,
    agent,
    admin,
):
    step(pickup, 1, agent, admin, require_signature=True)
    ticket = portal_raise(portal_user, pickup, {"count": 1})
    requests = [decision(ticket, actor) for actor in (agent, admin)]
    barrier = Barrier(2)

    def submit(options, compete=False):
        try:
            if compete:
                barrier.wait(timeout=10)
            workflow.sign_decision(**options)
            return "approved"
        except ValidationError as exc:
            if not compete:
                raise
            assert workflow.STALE in exc.messages
            return "stale"
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        with transaction.atomic():
            RequestTemplate.objects.select_for_update().get(pk=pickup.pk)
            with pytest.raises(ValidationError, match="settings"):
                pool.submit(submit, requests[0]).result(timeout=10)
        assert not SignOff.objects.exists()
        futures = [pool.submit(submit, data, True) for data in requests]
        assert sorted(item.result(timeout=15) for item in futures) == ["approved", "stale"]
    assert signing.intact(End.objects.get())
    assert SignOff.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_migration_preserves_setup_and_pinned_history(pickup, agent, admin):
    configured = step(pickup, 1, admin, require_signature=True)
    target = [("approvals", "0005_client_approval")]
    with pytest.raises(IrreversibleError, match="Signature"), transaction.atomic():
        MigrationExecutor(connection).migrate(target)
    ticket = staff_raise(agent, pickup, {"count": 1})
    configured.require_signature = False
    configured.save()
    with pytest.raises(IrreversibleError, match="history"), transaction.atomic():
        MigrationExecutor(connection).migrate(target)
    assert waiting(ticket).slot.require_signature


def test_valid_signature_can_have_no_disclosed_answers(pickup, portal_user, admin, monkeypatch):
    step(pickup, 1, admin, require_signature=True)
    ticket = portal_raise(portal_user, pickup, {"count": 3, "patient": PATIENT_SENTINEL})
    pickup.fields.filter(key="count").update(holds_patient_information=True)
    pickup.fields.filter(key="patient").update(holds_patient_information=False)

    def unexpected_read(value):
        pytest.fail("A withheld answer reached the signing formatter.")

    monkeypatch.setattr(signing, "read", unexpected_read)
    preview = signing.preview(admin, waiting(ticket))
    assert preview.has_withheld and not preview.answers
    workflow.sign_decision(**decision(ticket, admin))
    end = End.objects.get()
    assert signing.intact(end) and signing.shown_ids(end) == ()
    assert PATIENT_SENTINEL not in end.sign_off.content
    end.sign_off.checksum = "0" * 64
    assert signing.shown_ids(end) is None
