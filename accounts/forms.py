from allauth.account import forms as account_forms
from allauth.core import context
from allauth.mfa import app_settings as mfa_settings
from allauth.mfa.base.forms import AuthenticateForm, ReauthenticateForm
from allauth.mfa.models import Authenticator
from allauth.mfa.webauthn.forms import (
    AuthenticateWebAuthnForm,
    LoginWebAuthnForm,
    ReauthenticateWebAuthnForm,
)
from allauth.mfa.webauthn.internal import auth as webauthn
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _
from django.views.decorators.debug import sensitive_variables
from fido2.webauthn import UserVerificationRequirement

from .passwords import CHECKED_MINIMUM, guidance_html

# allauth's error code for an attempt refused by the failed sign-in limit.
TOO_MANY_ATTEMPTS = "too_many_login_attempts"


class AuthenticatorCodeLabel:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.has_totp = Authenticator.objects.filter(
            user=self.user, type=Authenticator.Type.TOTP
        ).exists()
        self.fields["code"].label = (
            _("Authenticator or recovery code") if self.has_totp else _("Recovery code")
        )


class RecordedLockout:
    """A code refused for too many failed attempts, before it was checked, is written to the
    account's sign-in history (accounts.signin_history). A code checked and not accepted is
    written by accounts.signin_log, from allauth's signal."""

    def clean_code(self):
        try:
            return super().clean_code()
        except ValidationError as error:
            if any(item.code == TOO_MANY_ATTEMPTS for item in error.error_list):
                from .models import SignInFactor
                from .signin_log import record_mfa_failure

                record_mfa_failure(
                    context.request,
                    self.user,
                    SignInFactor.SECOND_FACTOR,
                    reauthenticated=isinstance(self, ReauthenticateForm),
                    locked=True,
                )
            raise


class MFAAuthenticateForm(RecordedLockout, AuthenticatorCodeLabel, AuthenticateForm):
    pass


class MFAReauthenticateForm(RecordedLockout, AuthenticatorCodeLabel, ReauthenticateForm):
    pass


class RecordedWebAuthn:
    """allauth validates the key and rate limits the identified MFA step. Its key
    forms do not emit the failure signal that code forms emit."""

    @sensitive_variables()
    def clean_credential(self):
        from .models import SignInFactor
        from .signin_log import record_mfa_failure

        try:
            if "webauthn" not in mfa_settings.SUPPORTED_TYPES:
                raise ValidationError(_("Key sign-in is unavailable."))
            if not isinstance(self.cleaned_data["credential"], dict):
                raise ValidationError(_("Invalid key response."))
            if self.passwordless:
                # allauth keeps a single current challenge in this browser. Only
                # accept a challenge for which the library requires verification.
                state = webauthn.get_state() or {}
                if (
                    not mfa_settings.PASSKEY_LOGIN_ENABLED
                    or state.get("user_verification") != UserVerificationRequirement.REQUIRED
                ):
                    raise ValidationError(_("Start passkey sign-in again."))
            key = super().clean_credential()
            if self.passwordless and key.data.get("passwordless") is not True:
                raise ValidationError(_("This key is for the second step only."))
        except ValidationError as error:
            locked = any(item.code == TOO_MANY_ATTEMPTS for item in error.error_list)
            record_mfa_failure(
                context.request,
                self.user,
                SignInFactor.WEBAUTHN,
                reauthenticated=self.reauthenticated,
                locked=locked,
            )
            if locked:
                raise
            raise ValidationError(
                _("We could not verify this key. Try again or use another sign-in method."),
                code="invalid_key",
            ) from error
        if not self.reauthenticated:
            # Recheck this exact registered key under the account lock at session start.
            context.request.vr_sign_in_key = key.pk
        return key


class MFAAuthenticateWebAuthnForm(RecordedWebAuthn, AuthenticateWebAuthnForm):
    pass


class MFAReauthenticateWebAuthnForm(RecordedWebAuthn, ReauthenticateWebAuthnForm):
    pass


class MFALoginWebAuthnForm(RecordedWebAuthn, LoginWebAuthnForm):
    pass


class PasswordGuidance:
    """A new password's field states the rule for the account it is chosen for (accounts.
    passwords.guidance). Drawn with the form, from the second-factor rule as it stands then; once
    the form has checked a password, drawn again with the length that check used, so the page
    never states one length beside a refusal that names another."""

    guidance_field = "password1"
    guidance_own = True

    def guided_account(self):
        return self.user

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.draw_guidance()

    def draw_guidance(self, minimum=None):
        field = self.fields.get(self.guidance_field)
        if field is not None:
            field.help_text = guidance_html(
                self.guided_account(), own=self.guidance_own, minimum=minimum
            )
            # A bound field copies its field's help when the form first builds it (checking the
            # form builds them all), and a page may hold it already: give it this help too.
            bound = self._bound_fields_cache.get(self.guidance_field)
            if bound is not None:
                bound.help_text = field.help_text
                # Its inputs are drawn again too, with the errors the check found.
                bound.__dict__.pop("subwidgets", None)

    def full_clean(self):
        account = self.guided_account()
        if account is not None:
            try:
                delattr(account, CHECKED_MINIMUM)
            except AttributeError:
                pass
        super().full_clean()
        minimum = getattr(account, CHECKED_MINIMUM, None) if account is not None else None
        if minimum is not None:
            self.draw_guidance(minimum)


def record_current_password_refused(user):
    """A signed-in account's current password not accepted by a password form (Change password,
    and the admin console's own): a re-authentication that failed, in its sign-in history."""
    from .models import SignInEvent, SignInFactor
    from .signin_history import record

    record(
        user,
        SignInEvent.Kind.REAUTHENTICATION_FAILED,
        context.request,
        factor=SignInFactor.PASSWORD,
    )


class ChangePasswordForm(PasswordGuidance, account_forms.ChangePasswordForm):
    def clean_oldpassword(self):
        try:
            return super().clean_oldpassword()
        except ValidationError:
            record_current_password_refused(self.user)
            raise


class SetPasswordForm(PasswordGuidance, account_forms.SetPasswordForm):
    pass


class ResetPasswordKeyForm(PasswordGuidance, account_forms.ResetPasswordKeyForm):
    pass


class PasswordReauthenticateForm(account_forms.ReauthenticateForm):
    """allauth's re-authentication page (Your password, asked for again): every variable of its
    checking, and of what it calls, is left out of a traceback's report, as for every other form
    that asks for the password again (accounts.adapter.ClosedSignupAdapter.reauthenticate)."""

    @sensitive_variables()
    def full_clean(self):
        return super().full_clean()
