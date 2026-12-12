"""The shared signing contract. The apps test their own permissions, locks and record facts."""

import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace

import pytest
from allauth.core.context import request_context
from allauth.mfa import app_settings as mfa_settings
from allauth.mfa.totp.internal import auth as totp
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections, transaction
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.utils import timezone

from accounts import kept
from accounts.acting import hold_actor
from accounts.models import AccountSession, SignInEvent, SignInFactor, User
from accounts.sessions import SESSION_KEY
from core import signing, signing_policy, signoffs
from core.models import AuditEvent, SigningAttempts, SigningPolicy, SignOff, SignOffMeaning
from core.signing_forms import SigningForm

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin():
    user = User.objects.create_user("signing_admin", "admin@example.invalid")
    user.groups.add(Group.objects.get_or_create(name="admin")[0])
    return user


def change_policy(admin, *, reason="Review procedure updated.", **values):
    current = signing_policy.policy()
    return signing_policy.save_policy(
        actor=admin,
        reason=reason,
        expected_revision=current.revision,
        new={**signing_policy.values(current), **values},
    )


def test_policy_requires_admin_reason_and_current_revision(admin):
    original = signing_policy.policy()
    assert not SigningPolicy.objects.exists()
    assert original.independent_kinds == [
        "document_approval",
        "capa_plan",
        "capa_closing",
        "capa_verification",
        "audit_report",
    ]
    with pytest.raises(PermissionDenied):
        change_policy(
            User.objects.create_user("worker", "worker@example.invalid"), require_totp=True
        )
    with pytest.raises(ValidationError):
        change_policy(admin, reason=" ", independent_kinds=[])
    with pytest.raises(ValidationError):
        change_policy(admin, independent_kinds=["unlisted"])
    with pytest.raises(ValidationError):
        change_policy(admin, refusal_minutes=0)
    with pytest.raises(ValidationError):
        change_policy(admin, failure_limit=True)
    stored, changed = change_policy(admin, independent_kinds=["audit_report"])
    assert changed and stored.revision == 1
    assert not change_policy(admin)[1]
    with pytest.raises(ValidationError):
        signing_policy.save_policy(
            actor=admin, reason="Update", expected_revision=0, new=signing_policy.values(original)
        )
    (event,) = signing_policy.history()
    assert event.reason == "Review procedure updated." and event.actor == admin
    assert event.before == {**signing_policy.values(original), "revision": 0}
    assert event.after == {**signing_policy.values(stored), "revision": 1}


PASSWORD = "synthetic signing password"


@pytest.fixture
def signer():
    return User.objects.create_user("reviewer", "reviewer@example.invalid", PASSWORD)


@pytest.fixture
def session(signer):
    return AccountSession.objects.create(user=signer, factor=SignInFactor.PASSWORD_RECOVERY_CODE)


class ApprovalForm(SigningForm):
    signing_kind = "document_approval"


def submission(session, **changes):
    data = {
        "confirm_username": session.user.username,
        "confirm_password": PASSWORD,
        "signing_policy_revision": signing_policy.policy().revision,
        **changes,
    }
    request = RequestFactory().post("/sign/", data=data)
    request.user = session.user
    request.session = {SESSION_KEY: str(session.pk)}
    return ApprovalForm(data=request.POST, request=request)


def sign(signer, **values):
    return signoffs.sign(
        signer=signer,
        record_type="test.example",
        record_id=42,
        meaning=SignOffMeaning.APPROVED,
        facts={"number": "TEST-42"},
        **values,
    )


@signing.signing_attempt
@transaction.atomic
def save(*, actor, proof=None, contributors=(), fail=False):
    signer = hold_actor(actor)
    result = sign(
        signer,
        kind="document_approval",
        record_revision=7,
        contributors=contributors,
        proof=proof,
    )
    if fail:
        raise ValidationError("Change could not be saved.")
    return result


def refusals(signer):
    changes = AuditEvent.objects.filter(actor=signer, action=signing.REFUSED)
    events = SignInEvent.objects.filter(user=signer, kind=SignInEvent.Kind.SIGNING_REFUSED)
    assert changes.count() == events.count()
    return changes


def test_legacy_and_offline_evidence(signer):
    old = sign(signer)
    assert old.version == 1 and signoffs.intact(old)
    assert set(signoffs.signed(old)) == {
        "meaning",
        "record",
        "record_id",
        "record_type",
        "signed_at",
        "signer",
    }
    row = save(actor=signer)
    assert signoffs.intact(row)
    assert row.version == 2 and row.origin == "internal"
    assert not row.factors and not row.session_factor
    assert signoffs.signed(row)["record"] == signoffs.signed(old)["record"]


def test_web_signature_checks_current_session_and_binds_every_factor(session):
    form = submission(session)
    with request_context(form.request):
        with pytest.raises(ValidationError):
            sign(session.user)
        with pytest.raises(ValidationError):
            save(actor=session.user)
        assert form.check_signing()
        assert form.cleaned_data == {"signing_policy_revision": 0}
        row = save(actor=session.user, proof=form.proof)
        with pytest.raises(ValidationError):
            save(actor=session.user, proof=form.proof)
    assert SignOff.objects.count() == 1
    row.refresh_from_db()
    assert row.factors == ["username", "password"]
    assert row.session_factor == "password_recovery"
    assert row.origin == "web" and row.record_revision == 7 and row.policy_revision == 0
    assert row.kind == "document_approval" and signoffs.intact(row)
    assert PASSWORD not in row.content and session.user.password not in row.content
    for key, value in {
        "origin": "internal",
        "version": 1,
        "kind": "capa_plan",
        "factors": [],
        "session_factor": "",
        "record_revision": 6,
        "policy_revision": 1,
    }.items():
        changed = copy.copy(row)
        setattr(changed, key, value)
        assert not signoffs.intact(changed)
    assert set(form.request.session) == {SESSION_KEY}


@pytest.mark.parametrize(
    "field", ["confirm_username", "confirm_password", "signing_policy_revision"]
)
def test_incomplete_submission_is_logged_without_factor_checks(session, field):
    form = submission(session, **{field: ""})
    assert not form.check_signing()
    assert field in form.errors
    assert not SigningAttempts.objects.exists() and refusals(session.user).count() == 1


def test_failed_factors_share_one_counter_and_block_only_signing(admin, session):
    change_policy(admin, failure_limit=2, refusal_minutes=6)
    user = session.user
    missing_name = submission(session, confirm_username="another account")
    assert not missing_name.check_signing()
    assert "confirm_username" in missing_name.errors
    assert "another account" not in str(missing_name["confirm_username"])
    assert {"confirm_username", "confirm_password", "confirm_code"} <= set(
        missing_name.request.sensitive_post_parameters
    )
    assert not submission(session, confirm_password="private typed value").check_signing()
    attempts = SigningAttempts.objects.get(user=user)
    assert attempts.failures == 2
    assert timedelta(minutes=5) < attempts.refused_until - timezone.now() <= timedelta(minutes=6)
    blocked = submission(session)
    assert not blocked.check_signing()
    assert signing.BLOCKED in blocked.non_field_errors()
    assert not SignInEvent.objects.filter(
        user=user, kind=SignInEvent.Kind.REAUTHENTICATION_FAILED
    ).exists()
    history = refusals(user)
    assert history.count() == 3
    assert not history.filter(reason__contains="private typed value").exists()
    attempts.refresh_from_db()
    assert attempts.failures == 2
    attempts.refused_until = timezone.now()
    attempts.save()
    assert submission(session).check_signing()
    attempts.refresh_from_db()
    assert not attempts.failures and not attempts.refused_until


def test_refusal_histories_and_counter_are_atomic(session, monkeypatch):
    def failed_event(**kwargs):
        raise RuntimeError("History unavailable")

    monkeypatch.setattr(signing, "record_event", failed_event)
    with pytest.raises(RuntimeError):
        submission(session, confirm_password="wrong").check_signing()
    assert not SigningAttempts.objects.exists() and not refusals(session.user).exists()


def test_policy_change_and_failed_mutation_leave_no_signature(admin, session):
    user = session.user
    first = submission(session)
    assert first.check_signing()
    change_policy(admin, refusal_minutes=3)
    with request_context(first.request), pytest.raises(ValidationError, match="signing policy"):
        save(actor=user, proof=first.proof)
    stale = submission(session, signing_policy_revision=0)
    assert not stale.check_signing()
    refused = submission(session)
    assert refused.check_signing()
    with request_context(refused.request), pytest.raises(ValidationError, match="not be saved"):
        save(actor=user, proof=refused.proof, fail=True)
    assert not SignOff.objects.exists() and refusals(user).count() == 3
    assert not SigningAttempts.objects.get(user=user).failures


def test_independent_signer_and_account_recheck(admin, session):
    user = session.user
    form = submission(session)
    assert form.check_signing()
    with request_context(form.request), pytest.raises(ValidationError, match="did not work"):
        save(actor=user, proof=form.proof, contributors=[user.pk])
    change_policy(admin, independent_kinds=[])
    again = submission(session)
    assert again.check_signing()
    with request_context(again.request):
        assert save(actor=user, proof=again.proof, contributors=[user.pk])
    stale = submission(session)
    assert stale.check_signing()
    user.set_password("replacement password")
    user.save(update_fields=["password"])
    with request_context(stale.request), pytest.raises(ValidationError):
        save(actor=user, proof=stale.proof)
    assert SignOff.objects.count() == 1 and refusals(user).count() == 2


def test_signing_totp_requires_current_app(admin, session, monkeypatch):
    user = session.user
    change_policy(admin, require_totp=True)
    stale = submission(session, signing_policy_revision=0)
    assert not stale.check_signing()
    assert signing.STALE in stale.errors["signing_policy_revision"]
    assert stale["signing_policy_revision"].value() == "1"
    assert not submission(session, confirm_code="1234").check_signing()
    assert not SigningAttempts.objects.get(user=user).failures
    secret = totp.generate_totp_secret()
    app = totp.TOTP.activate(user, secret)
    invalid = submission(session, confirm_code="invalid")
    assert not invalid.check_signing()
    assert "confirm_code" in invalid.errors
    assert kept.keepable(invalid) == ([], [], [])
    markup = render_to_string("includes/signing_fields.html", {"form": invalid})
    for field in ("confirm_username", "confirm_password", "confirm_code"):
        assert f'name="{field}"' in markup and f'for="id_{field}"' in markup
    assert 'value="invalid"' not in markup and PASSWORD not in markup
    assert 'aria-invalid="true"' in markup
    counter = 60_000_000
    monkeypatch.setattr(
        totp, "time", SimpleNamespace(time=lambda: counter * mfa_settings.TOTP_PERIOD)
    )
    code = totp.format_hotp_value(totp.hotp_value(secret, counter))
    form = submission(session, confirm_code=code)
    assert form.check_signing()
    with request_context(form.request):
        row = save(actor=user, proof=form.proof)
    assert row.factors == ["username", "password", "totp"] and signoffs.intact(row)
    assert row.session_factor == "password_recovery"
    assert not SigningAttempts.objects.get(user=user).failures
    counter += 1
    while totp.format_hotp_value(totp.hotp_value(secret, counter)) == code:
        counter += 1
    replacement_code = totp.format_hotp_value(totp.hotp_value(secret, counter))
    second = submission(session, confirm_code=replacement_code)
    assert second.check_signing()
    app.instance.delete()
    totp.TOTP.activate(user, totp.generate_totp_secret())
    with request_context(second.request), pytest.raises(ValidationError):
        save(actor=user, proof=second.proof)
    assert SignOff.objects.count() == 1


def test_proof_is_bound_to_one_session_and_kind(session):
    form = submission(session)
    assert form.check_signing()
    other = AccountSession.objects.create(user=session.user)
    form.request.session[SESSION_KEY] = str(other.pk)
    with request_context(form.request), pytest.raises(ValidationError):
        save(actor=session.user, proof=form.proof)
    second = submission(session)
    second.signing_kind = "capa_plan"
    assert second.check_signing()
    with request_context(second.request), pytest.raises(ValidationError):
        save(actor=session.user, proof=second.proof)
    assert not SignOff.objects.exists() and refusals(session.user).count() == 2


@pytest.mark.django_db(transaction=True)
def test_simultaneous_wrong_entries_count_once_each(session):
    barrier = Barrier(2)

    def wrong():
        try:
            form = submission(session, confirm_password="incorrect")
            barrier.wait(timeout=30)
            return form.check_signing()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(wrong) for _ in range(2)]
        assert all(not attempt.result(timeout=60) for attempt in attempts)
    assert SigningAttempts.objects.get(user=session.user).failures == 2
    assert refusals(session.user).count() == 2
