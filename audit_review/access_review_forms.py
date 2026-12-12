"""The forms of access reviews (audit_review.access_reviews): which accounts to review, and the
review itself, with a Keep or Remove decision for each grant and the reviewer's signature."""

from django import forms

from accounts import confirmation
from clients.models import Client
from core import signing_policy
from core.forms import StyledForm
from core.signing_forms import SigningForm
from region_access.clients import staff_clients

from . import access_reviews, reviews
from .models import AccessScope, Decision


class ScopeForm(StyledForm, forms.Form):
    """Which accounts a review covers: staff accounts, or client portal accounts of every
    organization or of one. Read from the address (GET) or the review form (POST)."""

    scope = forms.ChoiceField(
        label="Accounts to review",
        choices=AccessScope.choices,
        initial=AccessScope.STAFF,
        required=False,
    )
    organization = forms.ModelChoiceField(
        label="Organization",
        queryset=Client.objects.none(),
        required=False,
        empty_label="Every organization",
    )

    def __init__(self, *args, reader, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["organization"].queryset = staff_clients(reader).order_by("name", "pk")
        self.limited = not access_reviews.all_organizations(reader)
        if self.limited:
            self.fields["organization"].empty_label = "Choose for client portal accounts"
            self.fields["organization"].help_text = "Review one organization at a time."

    def clean(self):
        data = super().clean()
        data["scope"] = data.get("scope") or AccessScope.STAFF
        if (
            self.limited
            and data["scope"] == AccessScope.PORTAL
            and "organization" in data
            and not data["organization"]
        ):
            self.add_error("organization", "Choose one client organization you can read.")
        if data.get("organization") is not None and data["scope"] != AccessScope.PORTAL:
            self.add_error(
                "organization", "Choose an organization only for client portal accounts."
            )
        return data

    def chosen(self):
        """(scope, organization) when the choice is accepted, else (staff, None)."""
        if self.is_valid():
            return self.cleaned_data["scope"], self.cleaned_data.get("organization")
        return AccessScope.STAFF, None


def shown(grants):
    """The `shown` value of a form over `grants`: their decision fields' names."""
    return ",".join(grant.field_name for grant in grants)


class AccessReviewForm(SigningForm):
    """Sign decisions for the grants shown. The form carries their initial fingerprint."""

    signing_kind = access_reviews.SIGNING_KIND
    password_required = "Enter your password to sign this review."

    scope = forms.ChoiceField(choices=AccessScope.choices, widget=forms.HiddenInput)
    organization = forms.IntegerField(required=False, widget=forms.HiddenInput)
    expected = forms.CharField(max_length=64, widget=forms.HiddenInput)
    # The decision fields the form showed, so that one drawn again can mark what is new.
    shown = forms.CharField(required=False, widget=forms.HiddenInput)
    findings = forms.CharField(
        label="Findings",
        required=False,
        max_length=access_reviews.TEXT_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="What you found, such as why a grant is to be removed. Refer to people by "
        "username.",
    )
    follow_up = forms.CharField(
        label="Follow-up",
        required=False,
        max_length=access_reviews.TEXT_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Who removes what and by when: a ticket number, for example.",
    )

    def __init__(self, *args, grants=(), request=None, **kwargs):
        super().__init__(*args, request=request, **kwargs)
        self.grants = list(grants)
        # Grants the form shows that it did not show when it was sent (drawn again after a change).
        self.changed = set()
        for grant in self.grants:
            self.fields[grant.field_name] = forms.ChoiceField(
                label=grant.label,
                choices=Decision.choices,
                widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
                error_messages={"required": access_reviews.UNDECIDED},
            )

    def accounts(self):
        """The grants grouped by account, each with its bound decision field."""
        groups = access_reviews.by_account(self.grants)
        for group in groups:
            group.rows = [
                (grant, self[grant.field_name], grant.field_name in self.changed)
                for grant in group.grants
            ]
        return groups

    def undecided(self):
        """How many grants the form shows without a decision chosen."""
        return sum(
            1 for grant in self.grants if self[grant.field_name].value() not in Decision.values
        )

    def decisions(self):
        """{grant key: decision} from the accepted form."""
        return {grant.key: self.cleaned_data[grant.field_name] for grant in self.grants}

    def redraw(self, grants, fingerprint, message, scope, organization=None):
        """Draw the form again over `grants`, the grants of `scope` and `organization` read as
        they stand now: the decisions sent are kept for the grants shown before and unchanged (the
        same field), the others are marked changed and undecided, the form posts that scope and the
        new reading's fingerprint, and only `message` is shown as an error. The signing details
        are asked for again."""
        sent = set(str(self.data.get("shown", "")).split(","))
        data = self.data.copy()
        data["scope"] = scope
        data["organization"] = str(organization.pk) if organization is not None else ""
        data["expected"] = fingerprint
        data["shown"] = shown(grants)
        data["signing_policy_revision"] = str(signing_policy.policy().revision)
        for name in (
            confirmation.USERNAME_FIELD,
            confirmation.PASSWORD_FIELD,
            confirmation.CODE_FIELD,
        ):
            data.pop(name, None)
        redrawn = type(self)(data, grants=grants, request=self.request)
        redrawn.changed = {grant.field_name for grant in grants if grant.field_name not in sent}
        redrawn.full_clean()
        for name in list(redrawn._errors):
            del redrawn._errors[name]
        redrawn.add_error(None, message)
        return redrawn


class ScheduleForm(StyledForm, forms.Form):
    first_due = forms.DateField(
        label="First review due",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="Set a date and interval to start. Clear both to stop scheduling reviews.",
    )
    interval_days = forms.IntegerField(
        label="Review every",
        min_value=1,
        max_value=reviews.MOST_INTERVAL,
        required=False,
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "unit": "days"}),
        help_text=f"Enter 1 to {reviews.MOST_INTERVAL} days after the last signing.",
    )
    reason = forms.CharField(
        label="Reason",
        max_length=reviews.TEXT_LIMIT,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="The audit history keeps your reason. Leave out patient details.",
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)

    def __init__(self, *args, last_signed, **kwargs):
        super().__init__(*args, **kwargs)
        if last_signed:
            del self.fields["first_due"]
            self.fields["interval_days"].help_text += " Leave blank to stop scheduling reviews."
