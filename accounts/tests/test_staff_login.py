"""The local account checks at the end of a staff sign-in."""

import pytest
from allauth.account.internal.flows.login import record_authentication
from allauth.account.internal.stagekit import LOGIN_SESSION_KEY
from django.urls import reverse

from accounts import compromised, signin_history
from accounts.models import AccountSession, SignInEvent, SignInFactor
from accounts.staff_sso_views import PENDING

from . import test_staff_sso as flow
from .test_compromised_password import NEW_PAGE, NEW_PASSWORD, choose
from .test_confirm_identity import code_for, with_authenticator
from .test_second_factor_enrolment import require, sign_in
from .test_sign_in_history import session_row

pytestmark = pytest.mark.django_db
provider = flow.provider
linked = flow.linked


@pytest.mark.parametrize(
    "change", ["disabled", "issuer", "client", "redirect", "trust", "deactivated"]
)
def test_settings_and_account_are_rechecked_after_the_challenge(client, linked, settings, change):
    secret = with_authenticator(linked.user)
    challenge = flow.staff_sign_in(client)
    assert challenge.url == reverse("mfa_authenticate")
    state = client.session[LOGIN_SESSION_KEY]["state"]
    assert state["staff_identity"] == linked.pk
    assert flow.SUBJECT not in str(dict(client.session))

    if change == "disabled":
        settings.STAFF_OIDC_CLIENT_ID = ""
    elif change == "issuer":
        settings.STAFF_OIDC_ISSUER += "/another"
    elif change == "client":
        settings.STAFF_OIDC_CLIENT_ID += "-new"
    elif change == "redirect":
        settings.PUBLIC_URL = "https://second-lab.example.invalid"
    elif change == "trust":
        settings.STAFF_OIDC_TRUST_SECOND_FACTOR = True
    else:
        linked.user.is_active = False
        linked.user.save(update_fields=["is_active"])

    response = client.post(challenge.url, {"code": code_for(secret)})
    flow.assert_refused(client, response, linked.user)
    assert LOGIN_SESSION_KEY not in client.session
    entry = SignInEvent.objects.get(user=linked.user)
    assert entry.kind == SignInEvent.Kind.REFUSED
    assert entry.factor == SignInFactor.OIDC_AUTHENTICATOR
    assert entry.ending == (
        AccountSession.Ending.DEACTIVATED
        if change == "deactivated"
        else AccountSession.Ending.IDENTITY_REFUSED
    )


@pytest.mark.parametrize("trusted", [True, False])
def test_staff_sign_in_still_requires_compromised_password_replacement(
    client, linked, settings, trusted
):
    settings.STAFF_OIDC_TRUST_SECOND_FACTOR = trusted
    require(staff=trusted)
    compromised.mark_compromised(
        actor=linked.linked_by,
        account_id=linked.user_id,
        drawn=compromised.drawn_password(linked.user),
        reason="Example password disclosed",
    )

    response = flow.staff_sign_in(client)
    assert client.get(response.url).url == NEW_PAGE
    assert choose(client, linked.user, NEW_PASSWORD).url == flow.DESTINATION
    assert not compromised.is_marked(linked.user_id)
    assert client.get(flow.DESTINATION).status_code == 200


def test_abandoned_staff_proof_cannot_count_for_another_sign_in(rf, linked):
    request = rf.get("/")
    request.session = {}
    record_authentication(request, linked.user, method="oidc")
    assert signin_history.sign_in_factor(request, linked.user) == ""
    assert not compromised.proved_beyond_password(request, linked.user)
    record_authentication(request, linked.user, method="password")
    assert signin_history.sign_in_factor(request, linked.user) == SignInFactor.PASSWORD


def test_local_sign_in_discards_an_unfinished_provider_request(client, linked):
    client.post(reverse("staff_sso_begin"))
    assert PENDING in client.session
    sign_in(client, linked.user)
    assert PENDING not in client.session
    assert session_row(client).factor == SignInFactor.PASSWORD
