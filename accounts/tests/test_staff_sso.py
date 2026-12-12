"""Staff sign-in through Django and allauth, with the provider calls kept in memory."""

import logging
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from unittest.mock import Mock

import pytest
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.totp.internal.auth import SECRET_SESSION_KEY
from django.core.cache import cache
from django.db import connections, transaction
from django.urls import reverse

from accounts import confirmation, oidc, staff_identities
from accounts.models import AccountSession, SignInEvent, SignInFactor, StaffIdentity, User
from core.models import AuditEvent
from jobs.models import Notice
from tests.test_review_session_list import backend_pid, wait_for_block

from .test_confirm_identity import code_for, with_authenticator
from .test_second_factor_enrolment import portal_account, reauthenticate, require, sign_in
from .test_sign_in_history import session_row

pytestmark = pytest.mark.django_db

ISSUER = "https://identity.example.invalid/department"
SUBJECT = "Staff-Example-42"
CODE = "example-sign-in-code"
DESTINATION = "/requests/?view=all"


@pytest.fixture(autouse=True)
def provider(settings, monkeypatch):
    settings.PUBLIC_URL = "https://lab.example.invalid"
    settings.STAFF_OIDC_ISSUER = ISSUER
    settings.STAFF_OIDC_CLIENT_ID = "example-lab"
    settings.STAFF_OIDC_CLIENT_SECRET = "in-memory-example"
    settings.STAFF_OIDC_TRUST_SECOND_FACTOR = False
    monkeypatch.setattr(oidc, "authorize", Mock(return_value=ISSUER + "/authorize"))
    monkeypatch.setattr(oidc, "identify", Mock(return_value=SUBJECT))
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def linked(make_user):
    return StaffIdentity.objects.create(
        user=make_user("linked_staff", "technical"),
        linked_by=make_user("staff_owner", is_staff=True, is_superuser=True),
        issuer=ISSUER,
        subject=SUBJECT,
    )


def remove(linked):
    staff_identities.unlink(
        actor=linked.linked_by,
        account_id=linked.user_id,
        reason="Moving to another provider",
        drawn=staff_identities.drawn_state(linked.user, linked, oidc.provider()),
    )


def staff_sign_in(client):
    start = client.post(reverse("staff_sso_begin"), {"next": DESTINATION})
    assert start.url == ISSUER + "/authorize"
    state = oidc.authorize.call_args.kwargs["state"]
    return client.get(reverse("staff_sso_callback"), {"state": state, "code": CODE})


def assert_signed_in(client, linked, factor):
    assert client.session["_auth_user_id"] == str(linked.user_id)
    row = session_row(client)
    assert row.user_id == linked.user_id and row.factor == factor and row.ended_at is None
    event = SignInEvent.objects.get(user=linked.user)
    assert (event.kind, event.factor, event.session) == (SignInEvent.Kind.SIGNED_IN, factor, row.pk)


def assert_refused(client, response, user):
    assert response.url == reverse("account_login")
    assert "_auth_user_id" not in client.session
    assert not AccountSession.objects.filter(ended_at=None).exists()
    assert not SignInEvent.objects.filter(kind=SignInEvent.Kind.SIGNED_IN).exists()
    user.refresh_from_db()
    assert user.last_login is None
    assert b"Staff single sign-on did not finish" in client.get(response.url).content


def test_linked_staff_sign_in_records_only_local_details(client, linked, settings, caplog):
    caplog.set_level(logging.INFO, logger="lab_ops.signin")
    assert staff_sign_in(client).url == DESTINATION
    assert_signed_in(client, linked, SignInFactor.OIDC)
    assert "signin.success user=linked_staff" in caplog.messages
    history = client.get(reverse("account-sign-ins")).content.decode()
    assert SignInFactor.OIDC.label in history
    recorded = [history, caplog.text, dict(client.session)]
    for model in (AccountSession, SignInEvent, AuditEvent, Notice):
        recorded.extend(model.objects.values())
    for value in (
        SUBJECT,
        CODE,
        settings.STAFF_OIDC_CLIENT_SECRET,
        *oidc.authorize.call_args.kwargs.values(),
    ):
        assert value not in str(recorded)


def test_an_email_matching_an_account_is_not_a_link(client, make_user):
    person = make_user("another_staff", "technical")
    oidc.identify.return_value = person.email
    accounts = set(User.objects.values_list("pk", flat=True))

    assert_refused(client, staff_sign_in(client), person)

    assert set(User.objects.values_list("pk", flat=True)) == accounts
    assert not StaffIdentity.objects.filter(user=person).exists()
    assert not SignInEvent.objects.filter(user=person).exists()


def test_a_deactivated_account_no_longer_signs_in(client, linked):
    linked.user.is_active = False
    linked.user.save(update_fields=["is_active"])
    assert_refused(client, staff_sign_in(client), linked.user)


@pytest.mark.parametrize("recovery", [False, True], ids=["authenticator", "recovery"])
def test_local_second_factor_completes_staff_sign_in(client, linked, recovery):
    secret = with_authenticator(linked.user)
    if recovery:
        code = RecoveryCodes.activate(linked.user).get_unused_codes()[0]
        factor = SignInFactor.OIDC_RECOVERY_CODE
    else:
        code = code_for(secret)
        factor = SignInFactor.OIDC_AUTHENTICATOR

    challenge = staff_sign_in(client)
    assert challenge.url == reverse("mfa_authenticate")
    assert "_auth_user_id" not in client.session
    assert not AccountSession.objects.filter(user=linked.user).exists()
    assert client.post(challenge.url, {"code": code}).url == DESTINATION
    assert_signed_in(client, linked, factor)


def test_required_setup_resumes_the_original_page_after_enrolment(client, linked):
    require(staff=True)
    assert staff_sign_in(client).url == DESTINATION
    setup = reverse("account-second-factor")
    assert client.get(DESTINATION).url == setup
    activate = reverse("mfa_activate_totp")
    assert client.get(activate).url.startswith(reverse("account_reauthenticate"))
    reauthenticate(client)
    assert client.get(activate).status_code == 200
    code = code_for(client.session[SECRET_SESSION_KEY])
    assert client.post(activate, {"code": code}).url == reverse("mfa_view_recovery_codes")
    assert client.get(setup).url == DESTINATION
    assert client.get(DESTINATION).status_code == 200


@pytest.mark.confirmation
@pytest.mark.parametrize("enrolled", [True, False])
def test_provider_trust_applies_only_to_that_sign_in(client, linked, settings, enrolled):
    require(staff=True)
    if enrolled:
        with_authenticator(linked.user)
    settings.STAFF_OIDC_TRUST_SECOND_FACTOR = True
    assert staff_sign_in(client).url == DESTINATION
    assert_signed_in(client, linked, SignInFactor.OIDC_TRUSTED)
    page = client.get(DESTINATION)
    assert page.status_code == 200
    assert not confirmation.current(page.wsgi_request)

    client.post(reverse("account_logout"))
    local = sign_in(client, linked.user)
    if enrolled:
        assert local.url == reverse("mfa_authenticate")
        assert "_auth_user_id" not in client.session
    else:
        assert client.get(local.url).url == reverse("account-second-factor")


@pytest.mark.parametrize("audience", ["administrator", "portal"])
def test_local_sign_in_stays_available_with_provider_configured(client, make_user, audience):
    if audience == "administrator":
        account = make_user("first_admin", "admin", is_staff=True, is_superuser=True)
        destination = reverse("admin:index")
    else:
        account = portal_account(make_user)
        destination = reverse("portal:home")

    assert sign_in(client, account, next_page=destination).url == destination
    assert client.get(destination).status_code == 200
    assert session_row(client).factor == SignInFactor.PASSWORD
    oidc.authorize.assert_not_called()
    oidc.identify.assert_not_called()


@pytest.mark.parametrize("change", ["relink", "role"])
def test_sign_in_rechecks_the_original_link_and_role_after_mfa(client, linked, change):
    secret = with_authenticator(linked.user)
    challenge = staff_sign_in(client)
    assert challenge.url == reverse("mfa_authenticate")
    if change == "relink":
        remove(linked)
        StaffIdentity.objects.create(
            user=linked.user, linked_by=linked.linked_by, issuer=ISSUER, subject=SUBJECT
        )
    else:
        linked.user.groups.clear()

    result = client.post(challenge.url, {"code": code_for(secret)})
    assert_refused(client, result, linked.user)
    refusal = SignInEvent.objects.get(user=linked.user)
    assert refusal.kind == SignInEvent.Kind.REFUSED
    assert refusal.ending == AccountSession.Ending.IDENTITY_REFUSED


@pytest.mark.django_db(transaction=True)
def test_sign_in_waits_for_a_link_removal_in_progress(client, linked):
    pids = Queue()

    def identify(*args, **kwargs):
        pids.put(backend_pid())
        return SUBJECT

    def sign_in_on_another_connection():
        try:
            return staff_sign_in(client)
        finally:
            connections.close_all()

    oidc.identify.side_effect = identify
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            remove(linked)
            # The other connection still sees the original link until this removal commits.
            worker = pool.submit(sign_in_on_another_connection)
            wait_for_block(worker, pids)
        response = worker.result(timeout=10)
    assert_refused(client, response, linked.user)
