"""Authorized signing previews, refusals and history through the staff ticket routes."""

# ruff: noqa: F811 - shared request-form fixtures
import pytest
from django.urls import reverse

from accounts.models import SignInEvent
from approvals import signing, work
from approvals.models import End
from approvals.tests.test_runtime import correct, step, waiting
from approvals.tests.test_work import detail, page
from core import signing_policy
from core.models import AccessKind, AccessRecord, AuditEvent, SigningAttempts, SignOff
from desk.services import STALE
from request_forms.tests.conftest import (  # noqa: F401
    PASSWORD,
    PATIENT_SENTINEL,
    admin,
    agent,
    capable,
    catalog,
    clinic,
    group,
    logistics,
    make_user,
    pickup,
    pickup_category,
    portal_user,
)
from request_forms.tests.test_pages import login
from request_forms.tests.test_values import portal_raise
from teams.models import TeamPolicy

pytestmark = pytest.mark.django_db


@pytest.fixture
def ticket(pickup, portal_user, capable):
    step(pickup, 1, capable, require_signature=True)
    return portal_raise(
        portal_user, pickup, {"count": 2, "handling": "Frozen", "patient": PATIENT_SENTINEL}
    )


def decide(ticket):
    return reverse("approvals:decide", args=[waiting(ticket).pk])


def submission(response):
    return {
        **{field.name: field.value() for field in response.context["form"].hidden_fields()},
        "confirm_username": response.wsgi_request.user.username,
        "confirm_password": PASSWORD,
        "outcome": "declined",
        "reason": "Check the route.",
        "reply": "Please confirm the date.",
    }


def test_signing_preview_and_refusal_are_recorded_without_disclosing_answers(
    client, ticket, capable, pickup, portal_user, agent
):
    url = decide(ticket)
    pickup.approval_steps.update(name="Changed step", instructions="Changed instructions")
    access = AccessRecord.objects.filter(kind=AccessKind.FORM_DETAILS, ticket_id=ticket.pk)
    login(client, agent)
    assert client.get(url).status_code == client.post(url, {}).status_code == 404
    assert not access.exists()
    client.logout()
    login(client, capable)
    assert client.head(url).status_code == 200 and not access.exists()
    response = client.get(url)
    assert access.get().account_id == capable.pk
    assert "no-store" in response["Cache-Control"]
    assert "Sign approval decision" in response.text
    assert "Review 1" in response.text and "Review the shipping request." in response.text
    assert "Changed step" not in response.text and "Changed instructions" not in response.text
    assert "Frozen" in response.text and "Protected answers are withheld" in response.text
    assert PATIENT_SENTINEL not in response.text and "Patient identifier" not in response.text
    data = submission(response)
    bad_password = "invalid-signing-entry"
    refused = client.post(url, {**data, "confirm_password": bad_password})
    assert "Incorrect password" in refused.text and bad_password not in refused.text
    assert data["reason"] in refused.text and data["reply"] in refused.text
    assert access.count() == 2
    assert SigningAttempts.objects.get(user=capable).failures == 1
    assert AuditEvent.objects.get(action="signing.refused").after == {"kind": signing.KIND}
    assert not End.objects.exists() and not SignOff.objects.exists()
    assert client.post(url, data).url == detail(ticket)
    assert access.count() == 2
    end = End.objects.get()
    signature = end.sign_off
    assert signature.meaning == "rejected" and signature.factors == ["username", "password"]
    assert signing.intact(end)
    assert all(
        private not in signature.content
        for private in (PATIENT_SENTINEL, "Frozen", PASSWORD, data["reply"], data["reason"])
    )
    capable.first_name = "Renamed"
    capable.save()
    history = page(client, detail(ticket))
    assert signature.signer_name in history and signature.signer_roles in history
    assert signature.checksum in history and "Rejected" in history
    assert PATIENT_SENTINEL not in history
    client.logout()
    login(client, portal_user)
    assert client.get(url).status_code == 403
    portal = page(client, reverse("portal:request-detail", args=[ticket.number]))
    assert data["reply"] in portal and data["reason"] not in portal
    assert signature.checksum not in portal and "Sign approval decision" not in portal


def test_changed_or_reclassified_answers_must_be_reviewed_again(
    client, ticket, capable, agent, pickup
):
    login(client, capable)
    url = decide(ticket)
    data = submission(client.get(url))
    correct(ticket, agent, count=5)
    stale = client.post(url, data)
    assert STALE in stale.text and data["reason"] in stale.text
    assert "confirm_password" not in stale.text and "Frozen" not in stale.text
    data = submission(client.get(url))
    handling = pickup.fields.filter(key="handling")
    handling.update(holds_patient_information=True)
    refused = client.post(url, data)
    assert "history_boundary" in refused.context["form"].errors
    assert "Frozen" not in refused.text and PASSWORD not in refused.text
    assert data["reason"] in refused.text and data["reply"] in refused.text
    assert not End.objects.exists() and not SignOff.objects.exists()
    assert client.post(url, submission(refused)).url == detail(ticket)
    handling.update(holds_patient_information=False)
    event = work.steps(capable, ticket)[0].history[-1]
    assert event.answers == [("Number of coolers", ["5"])]
    assert event.signature_intact and event.withheld
    assert client.post(url, data).status_code == 200
    assert End.objects.count() == SignOff.objects.count() == 1


def test_policy_refresh_requires_new_factors_and_never_echoes_them(client, ticket, capable, admin):
    login(client, capable)
    url = decide(ticket)
    data = submission(client.get(url))
    signing_policy.save_policy(
        actor=admin,
        new={**signing_policy.values(signing_policy.policy()), "require_totp": True},
        expected_revision=0,
        reason="Require an authenticator.",
    )
    response = client.post(url, data)
    assert "signing policy changed" in response.text and "Authenticator code" in response.text
    assert PASSWORD not in response.text and data["reason"] in response.text
    response = client.post(url, {**submission(response), "confirm_code": "invalid-entry"})
    assert "Set up an authenticator app" in response.text
    assert "invalid-entry" not in response.text and PASSWORD not in response.text
    assert not End.objects.exists() and not SignOff.objects.exists()


def test_failed_signature_redraw_rechecks_scope(client, ticket, capable, monkeypatch):
    login(client, capable)
    url = decide(ticket)
    data = submission(client.get(url))
    from core import signing as checks

    def lose_access(*args, **kwargs):
        capable.groups.clear()
        return None, (None, "Sign again.")

    monkeypatch.setattr(checks, "check_factors", lose_access)
    response = client.post(url, data)
    assert response.status_code in (403, 404)
    assert AuditEvent.objects.get(action="signing.refused").after == {"kind": signing.KIND}
    assert SignInEvent.objects.filter(kind=SignInEvent.Kind.SIGNING_REFUSED).count() == 1
    assert "Frozen" not in response.text and PATIENT_SENTINEL not in response.text
    assert not End.objects.exists() and not SignOff.objects.exists()


def test_assigned_staff_can_sign_without_gaining_ordinary_ticket_rights(
    client, pickup, agent, portal_user
):
    step(pickup, 1, agent, require_signature=True)
    TeamPolicy.objects.create(is_enabled=True)
    ticket = portal_raise(portal_user, pickup, {"count": 2, "patient": PATIENT_SENTINEL})
    login(client, agent)
    url = decide(ticket)
    response = client.get(url)
    assert "Number of coolers" in response.text
    assert "reply" not in response.context["form"].fields
    assert PATIENT_SENTINEL not in response.text
    data = submission(response)
    assert client.post(url, data).url == reverse("approvals:todo")
    assert not ticket.entries.filter(body=data["reply"]).exists()
    assert client.get(detail(ticket)).status_code == client.get(url).status_code == 404


def test_unverified_signature_hides_evidence_and_warns_the_reader(
    client, ticket, capable, monkeypatch
):
    login(client, capable)
    url = decide(ticket)
    assert client.post(url, submission(client.get(url))).url == detail(ticket)
    monkeypatch.setattr(signing, "shown_ids", lambda end: None)
    history = page(client, detail(ticket))
    assert "Signature could not be verified" in history
    assert End.objects.get().sign_off.checksum not in history
    assert not work.steps(capable, ticket)[0].history[-1].answers
