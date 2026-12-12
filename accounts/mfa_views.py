"""Keep each allauth change, its audit event and its security notice in one transaction.

Every change locks the account before writing. The audit records only factor IDs, types
and times. For a self-service removal allauth also deletes recovery codes if this was the
last key or app. Adding the first factor issues codes in the same transaction.

allauth sends some signals (key addition and removals) before commit. A receiver could
see a change that rolls back. This application has no such receiver.
"""

from contextlib import contextmanager

from allauth.mfa.adapter import get_adapter
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes import views as recovery_code_views
from allauth.mfa.recovery_codes.internal.flows import can_generate_recovery_codes
from allauth.mfa.totp import views as totp_views
from allauth.mfa.totp.internal.auth import SECRET_SESSION_KEY
from allauth.mfa.webauthn import views as key_views
from allauth.mfa.webauthn.forms import AddWebAuthnForm
from allauth.mfa.webauthn.internal import auth, flows
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.debug import sensitive_variables

from core import protection
from core.audit import record_event
from jobs.actor import is_system_account

from . import security_notices
from .enrolment import ENROLMENT_ROUTE
from .models import User
from .protection import PENDING_TOTP_PURPOSE

TOTP = Authenticator.Type.TOTP
WEBAUTHN = Authenticator.Type.WEBAUTHN
RECOVERY_CODES = Authenticator.Type.RECOVERY_CODES
REASON = "Two-factor authentication page; secrets and codes not recorded"


def _lock_account(request):
    """The person's account row, locked until the change commits (allauth's own Generate locks it
    too, after this)."""
    from .acting import share_access
    from .session_list import lock_endings
    from .sessions import SessionEnded, hold_acting_session

    # Match password changes and session endings. A session closed while a
    # device was responding must not be able to save a new sign-in method.
    lock_endings(request.user.pk)
    share_access([request.user.pk])
    account = User.objects.select_for_update().filter(pk=request.user.pk, is_active=True).first()
    if (
        account is None
        or account.credentials_locked
        or is_system_account(account)
        or account.password != request.user.password
    ):
        raise PermissionDenied
    if not hold_acting_session(account):
        raise SessionEnded
    return account


def _snapshot(factor):
    return {
        "authenticator_id": factor.pk,
        "type": factor.type,
        "created_at": factor.created_at.isoformat(),
        "last_used_at": factor.last_used_at.isoformat() if factor.last_used_at else None,
    }


def _factors(account, types):
    factors = Authenticator.objects.filter(user_id=account.pk, type__in=types).order_by("pk")
    return [_snapshot(factor) for factor in factors]


def _added(account, added):
    types = [factor["type"] for factor in added]
    events = [security_notices.ADDED]
    if RECOVERY_CODES in types:
        events.append(security_notices.CODES_REPLACED)
    record_event(
        actor=account,
        action="account.authenticator_added",
        obj=account,
        after={"authenticators": added},
        reason=REASON,
    )
    security_notices.record(account, events, by="self", types=types)


def _removed(account, before):
    left = set(Authenticator.objects.filter(user_id=account.pk).values_list("pk", flat=True))
    removed = [factor for factor in before if factor["authenticator_id"] not in left]
    record_event(
        actor=account,
        action="account.authenticator_removed",
        obj=account,
        before={"authenticators": removed},
        reason=REASON,
    )
    security_notices.record(
        account, [security_notices.REMOVED], by="self", types=[f["type"] for f in removed]
    )


@contextmanager
def _factor_change(request):
    # allauth queues success before commit for removals and key additions. Restore
    # the original queue on rollback, including at commit. Any other message from
    # a signal receiver during the change goes too (none here).
    queued = getattr(getattr(request, "_messages", None), "_queued_messages", None)
    before = list(queued) if isinstance(queued, list) else None
    try:
        with transaction.atomic():
            yield _lock_account(request)
    except BaseException:
        if before is not None:
            queued[:] = before
        raise


class FactorPage:
    def render_to_response(self, context, **response_kwargs):
        # allauth can resume the original form during a reauthentication POST. Help
        # belongs to the page the person sees, even when the URL still names that POST.
        self.request.documentation_page = (self.help_route, self.kwargs)
        return super().render_to_response(context, **response_kwargs)


class ActivateTOTPView(FactorPage, totp_views.ActivateTOTPView):
    help_route = "mfa_activate_totp"

    @sensitive_variables()
    def get_form(self, form_class=None):
        # allauth uses the session to keep the setup secret between form display and POST.
        # Its form needs plaintext during construction. Restore protected storage before
        # session middleware can save, including when construction fails.
        session = self.request.session
        stored_secret = session.get(SECRET_SESSION_KEY)
        submitted_secret = None
        if self.request.method in {"POST", "PUT"} and stored_secret is not None:
            submitted_secret = protection.reveal(stored_secret, purpose=PENDING_TOTP_PURPOSE)
            if submitted_secret != stored_secret:
                session[SECRET_SESSION_KEY] = submitted_secret
        try:
            return super().get_form(form_class)
        finally:
            if protection.enabled():
                secret = session.pop(SECRET_SESSION_KEY, None)
                if secret is not None:
                    session[SECRET_SESSION_KEY] = (
                        stored_secret
                        if secret == submitted_secret
                        else protection.protect(secret, purpose=PENDING_TOTP_PURPOSE)
                    )

    def form_valid(self, form):
        with transaction.atomic():
            account = _lock_account(self.request)
            if Authenticator.objects.filter(user_id=account.pk, type=TOTP).exists():
                return HttpResponseRedirect(reverse("mfa_deactivate_totp"))
            response = super().form_valid(form)
            codes = self.did_generate_recovery_codes
            added = _factors(account, [TOTP, RECOVERY_CODES] if codes else [TOTP])
            _added(account, added)
        return response


class DeactivateTOTPView(FactorPage, totp_views.DeactivateTOTPView):
    help_route = "mfa_deactivate_totp"

    def form_valid(self, form):
        with _factor_change(self.request) as account:
            before = _factors(account, [TOTP, RECOVERY_CODES])
            if self.authenticator.pk not in {factor["authenticator_id"] for factor in before}:
                return HttpResponseRedirect(self.get_success_url())  # removed meanwhile
            response = super().form_valid(form)
            _removed(account, before)
        return response


class RegistrationForm(AddWebAuthnForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "passwordless" in self.fields:
            self.fields["passwordless"].help_text = (
                "Leave this off to use the key only as a second factor. Turn it on to also "
                "sign in with a passkey. Your device must support passkeys and verify you "
                "with a PIN, fingerprint or face scan."
            )

    def clean(self):
        credential = self.cleaned_data.get("credential")
        if not isinstance(credential, dict) or not credential:
            raise ValidationError("Use your key to finish setup.")
        try:
            data = super().clean()
            registration = auth.parse_registration_response(credential)
        except (ValidationError, TypeError, ValueError) as exc:
            # allauth uses a code-entry error for an unverified or expired response.
            raise ValidationError(
                "The key could not be verified. Try again or use another key."
            ) from exc
        binding = registration.response.attestation_object.auth_data
        self.credential_id = binding.credential_data.credential_id
        return data


class AddWebAuthnView(FactorPage, key_views.AddWebAuthnView):
    help_route = "mfa_add_webauthn"

    form_class = RegistrationForm

    def get_context_data(self, **kwargs):
        # allauth creates fresh options but drops the submitted form. Retain its
        # errors without trying to validate the same registration a second time.
        context = super().get_context_data(**kwargs)
        context.update(kwargs)
        return context

    def form_valid(self, form):
        with _factor_change(self.request) as account:
            if auth.get_authenticator_by_credential_id(account, form.credential_id):
                form.add_error(None, "This key is already on your account.")
                return self.form_invalid(form)
            key, codes = flows.add_authenticator(
                self.request,
                name=form.cleaned_data["name"],
                credential=form.cleaned_data["credential"],
            )
            # Discoverability alone does not mean the person chose passkey sign-in.
            key.data["passwordless"] = form.cleaned_data.get("passwordless", False)
            key.save(update_fields=["data"])
            self.did_generate_recovery_codes = bool(codes)
            _added(account, [_snapshot(key)] + ([_snapshot(codes)] if codes else []))
        return HttpResponseRedirect(self.get_success_url())


class ExistingKey:
    # Django's DeleteView also defines delete(), outside its form flow.
    http_method_names = ["get", "head", "post", "options"]

    def get_queryset(self):
        keys = super().get_queryset()  # allauth restricts this to the person's own keys
        return keys.select_for_update() if self.request.method == "POST" else keys

    def post(self, request, *args, **kwargs):
        try:
            with _factor_change(request) as self.account:
                return super().post(request, *args, **kwargs)
        except Http404:
            messages.warning(request, "That key is no longer on your account.")
            return redirect("mfa_list_webauthn")


class RemoveWebAuthnView(FactorPage, ExistingKey, key_views.RemoveWebAuthnView):
    help_route = "mfa_remove_webauthn"

    def form_valid(self, form):
        before = [_snapshot(self.object), *_factors(self.account, [RECOVERY_CODES])]
        response = super().form_valid(form)
        _removed(self.account, before)
        return response


class EditWebAuthnView(FactorPage, ExistingKey, key_views.EditWebAuthnView):
    help_route = "mfa_edit_webauthn"

    def form_valid(self, form):
        if form.cleaned_data["name"] == self.object.wrap().name:
            return HttpResponseRedirect(self.get_success_url())
        response = super().form_valid(form)
        record_event(
            actor=self.account,
            action="account.authenticator_renamed",
            obj=self.account,
            after={"authenticators": [_snapshot(self.object)]},
            reason=REASON,
        )
        security_notices.record(
            self.account, [security_notices.RENAMED], by="self", types=[WEBAUTHN]
        )
        messages.success(self.request, "Key name updated.")
        return response


class GenerateRecoveryCodesView(FactorPage, recovery_code_views.GenerateRecoveryCodesView):
    help_route = "mfa_generate_recovery_codes"

    def get(self, request, *args, **kwargs):
        # During required setup the account has no eligible app or key yet.
        if request.vr_second_factor_pending:
            return redirect(ENROLMENT_ROUTE)
        return super().get(request, *args, **kwargs)

    def form_valid(self, form):
        with transaction.atomic():
            account = _lock_account(self.request)
            if not can_generate_recovery_codes(account):  # last factor removed meanwhile
                refused = get_adapter().validation_error("cannot_generate_recovery_codes")
                form.add_error(None, refused)  # as allauth's form refuses it
                return self.form_invalid(form)
            before = _factors(account, [RECOVERY_CODES])
            response = super().form_valid(form)
            record_event(
                actor=self.request.user,
                action="account.recovery_codes_replaced",
                obj=account,
                before={"authenticators": before},
                after={"authenticators": _factors(account, [RECOVERY_CODES])},
                reason=REASON,
            )
            security_notices.record(
                account, [security_notices.CODES_REPLACED], by="self", types=[RECOVERY_CODES]
            )
        return response


# Each view's own transaction is the change's whole transaction, also where a deployment wraps
# every request in one (ATOMIC_REQUESTS): it commits, or fails, before the response is made, so a
# removal that fails at its commit takes allauth's message back with it. Accepted limit: with
# ATOMIC_REQUESTS (this release does not set it), a removal resumed by allauth's re-authentication
# page runs inside that page's request transaction, which commits after this view returns, so a
# failure at that commit leaves allauth's message.
activate_totp = transaction.non_atomic_requests(ActivateTOTPView.as_view())
deactivate_totp = transaction.non_atomic_requests(DeactivateTOTPView.as_view())
generate_recovery_codes = transaction.non_atomic_requests(GenerateRecoveryCodesView.as_view())
add_webauthn = transaction.non_atomic_requests(AddWebAuthnView.as_view())
edit_webauthn = transaction.non_atomic_requests(EditWebAuthnView.as_view())
remove_webauthn = transaction.non_atomic_requests(RemoveWebAuthnView.as_view())
