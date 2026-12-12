"""Fresh signing details for a module's own form. Never use a remembered confirmation."""

from django import forms
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation, sessions

from . import signing, signing_policy
from .forms import StyledForm


class SigningForm(StyledForm, forms.Form):
    signing_kind = None
    password_help = "Type your password again for this signature."
    password_required = "Enter your password to sign."
    no_password = signing.NO_PASSWORD
    proof = None
    signing_history = None

    def __init__(self, *args, request=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.request = request
        current = signing_policy.policy()
        self.fields["signing_policy_revision"] = forms.IntegerField(
            widget=forms.HiddenInput,
            min_value=0,
            initial=current.revision,
            error_messages={"required": signing.STALE, "invalid": signing.STALE},
        )
        # CodeInput omits the typed value on redisplay and from the kept draft.
        self.fields[confirmation.USERNAME_FIELD] = confirmation.ConfirmationField(
            label="Your username",
            strip=False,
            max_length=150,
            widget=confirmation.CodeInput(
                attrs={
                    "class": "form-control",
                    "autocomplete": "off",
                    "spellcheck": "false",
                    "autocapitalize": "none",
                }
            ),
            error_messages={"required": "Enter your username to sign."},
        )
        password = confirmation.password_field()
        password.help_text = self.password_help
        password.error_messages["required"] = self.password_required
        self.fields[confirmation.PASSWORD_FIELD] = password
        if current.require_totp:
            code = confirmation.code_field()
            code.label = "Authenticator code"
            code.help_text = (
                "Use a new code from your authenticator app. Recovery codes cannot sign."
            )
            code.error_messages["required"] = "Enter a code from your authenticator app to sign."
            code.widget.attrs["inputmode"] = "numeric"
            self.fields[confirmation.CODE_FIELD] = code
        if request is not None:
            confirmation.mark_sensitive(request)

    def bind_history(self, family, pk, *, kinds=None):
        """Read the exact history displayed for this signing, before any validation."""
        from django.core.exceptions import PermissionDenied
        from django.db import transaction

        from accounts.acting import holding

        from .history import read_history

        if self._errors is not None:
            raise RuntimeError("Bind the signing history before validating the form.")
        kinds = (self.signing_kind,) if kinds is None else kinds
        if self.request.method == "POST":
            # Take the actor gate before the record, even under a surrounding transaction.
            with transaction.atomic(), holding(self.request.user) as actor:
                if actor is None:
                    raise PermissionDenied
                self.signing_history = read_history(actor, family, pk, kinds=kinds)
        else:
            self.signing_history = read_history(self.request.user, family, pk, kinds=kinds)
        message = "Review the latest history before signing."
        self.fields["history_boundary"] = forms.CharField(
            widget=forms.HiddenInput,
            initial=self.signing_history.boundary,
            max_length=128,
            error_messages={"required": message, "max_length": message},
        )
        return self

    def clean_history_boundary(self):
        from django.utils.crypto import constant_time_compare

        value = self.cleaned_data["history_boundary"]
        if not constant_time_compare(value, self.signing_history.boundary):
            raise forms.ValidationError("The record history changed. Review it before signing.")
        return value

    def clean_signing_policy_revision(self):
        revision = self.cleaned_data["signing_policy_revision"]
        if revision != self.fields["signing_policy_revision"].initial:
            raise forms.ValidationError(signing.STALE)
        return revision

    @property
    def password(self):
        return self[confirmation.PASSWORD_FIELD]

    @sensitive_variables()
    def full_clean(self):
        super().full_clean()
        if self.is_bound:
            # A corrected submission must carry the policy now displayed, including a newly
            # required code, without losing ordinary input from a stale submission.
            if "signing_policy_revision" in self.errors:
                self.data = self.data.copy()
                self.data["signing_policy_revision"] = str(
                    self.fields["signing_policy_revision"].initial
                )
            if "history_boundary" in self.errors:
                self.data = self.data.copy()
                self.data[self.add_prefix("history_boundary")] = self.signing_history.boundary
            for name in (
                confirmation.USERNAME_FIELD,
                confirmation.PASSWORD_FIELD,
                confirmation.CODE_FIELD,
            ):
                self.cleaned_data.pop(name, None)

    def refused(self):
        signing.refused(self.request, self.signing_kind)

    @sensitive_variables()
    def check_signing(self):
        if not self.is_valid():
            self.refused()
            return False
        if self.proof is not None:
            return False
        try:
            self.proof, error = signing.check_factors(
                self.request,
                kind=self.signing_kind,
                revision=self.cleaned_data["signing_policy_revision"],
                history_boundary=self.cleaned_data.get("history_boundary", ""),
                username=self[confirmation.USERNAME_FIELD].data,
                password=self.password.data,
                code=self[confirmation.CODE_FIELD].data
                if confirmation.CODE_FIELD in self.fields
                else "",
            )
        except sessions.SessionEnded:
            self.refused()
            raise
        if error:
            name, message = error
            self.add_error(name, self.no_password if message == signing.NO_PASSWORD else message)
            return False
        return True

    check_password = check_signing
