"""Complete a verified staff sign-in through the usual allauth login and session checks."""

from dataclasses import dataclass

from allauth.account.internal.flows.login import perform_login, record_authentication
from allauth.account.internal.stagekit import clear_login
from allauth.account.models import Login
from allauth.account.stages import LoginStage, LoginStageController
from allauth.mfa.stages import AuthenticateStage

from .models import OIDC_FACTORS, SignInFactor


def complete(request, identity, *, redirect_url, trust_second_factor, configuration_id):
    # Replace any unfinished login in this browser. Carry only the local link's id,
    # the trust decision and a digest of the configuration across the MFA challenge.
    clear_login(request)
    login = Login(
        user=identity.user,
        redirect_url=redirect_url,
        state={
            "staff_identity": identity.pk,
            "trust_second_factor": trust_second_factor,
            "configuration_id": configuration_id,
        },
    )
    record_authentication(request, identity.user, method="oidc")
    if trust_second_factor:
        LoginStageController(request, login).set_handled(AuthenticateStage.key)
    return perform_login(request, login)


class StaffLoginStage(LoginStage):
    """Hand this login's proof to the adapter just before allauth discards its login state."""

    key = "staff_identity"

    def handle(self):
        state = self.login.state
        if "staff_identity" in state:
            self.request.vr_staff_login = Proof(
                state["staff_identity"], state["trust_second_factor"], state["configuration_id"]
            )
        return None, True


@dataclass(frozen=True)
class Proof:
    identity_id: int
    trusted: bool
    configuration_id: str

    def allowed(self, user, factor):
        """Recheck the link and provider policy with the account held at session start."""
        from core.second_factor import has_second_factor

        from . import oidc, staff_identities
        from .staff_sso_views import configuration_id

        provider = oidc.provider()
        if not provider or configuration_id(provider) != self.configuration_id:
            return False
        if factor not in OIDC_FACTORS or provider.trust_second_factor != self.trusted:
            return False
        if self.trusted != (factor == SignInFactor.OIDC_TRUSTED):
            return False
        if factor == SignInFactor.OIDC and has_second_factor(user):
            # An authenticator may have been added since the MFA stage ran.
            return False
        return staff_identities.current(user, self.identity_id, provider.issuer)
