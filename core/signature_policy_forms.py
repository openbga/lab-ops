"""The administrator's signing policy form, including confirmation before saving."""

from django import forms

from accounts.confirmation import ConfirmIdentity

from . import signing_policy
from .lab_profile_forms import GroupedForm

POLICY_LABELS = {
    "require_totp": "Require an authenticator code at signing",
    "failure_limit": "Failed attempts before a pause",
    "refusal_minutes": "Signing pause",
    "independent_kinds": "Require an independent signer for",
}


class SigningPolicyForm(ConfirmIdentity, GroupedForm, forms.Form):
    require_totp = forms.BooleanField(
        label=POLICY_LABELS["require_totp"],
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        help_text="Ask for a code from the signer's authenticator app at every signing. "
        "Signers must have an app set up to sign when this is on.",
    )
    failure_limit = forms.IntegerField(
        label=POLICY_LABELS["failure_limit"],
        min_value=signing_policy.FAILURE_LIMIT_MIN,
        max_value=signing_policy.FAILURE_LIMIT_MAX,
        help_text=f"From {signing_policy.FAILURE_LIMIT_MIN} to {signing_policy.FAILURE_LIMIT_MAX} "
        "consecutive attempts with incorrect signing details, counted separately for each account.",
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
    )
    refusal_minutes = forms.IntegerField(
        label=POLICY_LABELS["refusal_minutes"],
        min_value=signing_policy.REFUSAL_MINUTES_MIN,
        max_value=signing_policy.REFUSAL_MINUTES_MAX,
        help_text=f"From {signing_policy.REFUSAL_MINUTES_MIN} to "
        f"{signing_policy.REFUSAL_MINUTES_MAX} minutes.",
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "unit": "min"}),
    )
    independent_kinds = forms.MultipleChoiceField(
        label=POLICY_LABELS["independent_kinds"],
        choices=signing_policy.INDEPENDENCE_CHOICES.items(),
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text="For each selected step, the person signing must be someone who did not do "
        "the work they are signing.",
    )
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        help_text="Kept with the change in the history on Security settings.",
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    groups = (
        ("Signing details and limits", ["require_totp", "failure_limit", "refusal_minutes"]),
        ("Independence", ["independent_kinds"]),
        ("Reason for the change", ["reason"]),
    )
