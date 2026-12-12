"""Choices and form fields for recurring staff declarations."""

from django import forms
from django.core.exceptions import PermissionDenied

from accounts.models import User
from core.change_reasons import reason_field
from core.forms import GroupedForm, SearchFilter, StyledForm
from core.lookups import Lookup, RemoteSelectMultiple, register, staff_label
from core.signing_forms import SigningForm

from . import selectors, services, signing


def _people(request):
    if not selectors.can_assign(request.user):
        raise PermissionDenied
    return selectors.assignees(request.user)


register(
    Lookup(
        "declaration-people",
        _people,
        ("first_name", "last_name", "username"),
        ("last_name", "first_name", "username", "pk"),
        label=staff_label,
    )
)


class DeclarationFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False,
        choices=[
            ("", "Any status"),
            ("unsigned", "Awaiting signature"),
            ("signed", "Signed"),
            ("stopped", "Stopped"),
        ],
    )
    review = forms.ChoiceField(
        required=False,
        choices=[("", "Any review status"), ("pending", "Awaiting review")],
    )


class PeopleField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, person):
        return staff_label(person)


class AssignForm(GroupedForm, StyledForm, forms.Form):
    people = PeopleField(
        label="Staff members",
        queryset=User.objects.none(),
        widget=RemoteSelectMultiple("declaration-people"),
        help_text=f"Choose up to {services.MAX_PEOPLE} people. Each gets a separate assignment.",
    )
    title = forms.CharField(max_length=160)
    statement = forms.CharField(
        max_length=4000,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text="Enter the exact wording each person will sign.",
    )
    first_due_on = forms.DateField(
        label="First due date",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        help_text="Staff can sign as soon as you assign the declaration.",
    )
    repeat_months = forms.IntegerField(
        label="Repeat interval",
        min_value=1,
        max_value=1200,
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "unit": "months"}),
        help_text="Enter 1 to 1200 whole months from each signing date.",
    )
    groups = (
        ("Declaration", (("people", "col-12"), ("title", "col-12"), ("statement", "col-12"))),
        ("Schedule", (("first_due_on", "col-md-6"), ("repeat_months", "col-md-6"))),
    )

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["people"].queryset = selectors.assignees(actor)


class SignForm(SigningForm):
    signing_kind = signing.KIND
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    shown_digest = forms.CharField(widget=forms.HiddenInput, min_length=64, max_length=64)
    has_interest = forms.TypedChoiceField(
        label="Do you have an interest to disclose?",
        choices=[("yes", "Yes"), ("no", "No")],
        coerce=lambda value: value == "yes",
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )
    disclosure = forms.CharField(
        label="Interest details",
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="If you chose Yes, describe the interest. Otherwise leave this blank.",
    )
    reason = reason_field(
        label="Reason for signing early",
        help_text="Explain the correction or update. Your earlier response stays on record.",
    )

    def __init__(self, *args, preview, **kwargs):
        super().__init__(*args, **kwargs)
        if not preview or not preview["early"]:
            if self.initial.get("reason") or self.data.get("reason"):
                # Keep a reason already entered if the due date arrived while the form was open.
                self.fields["reason"].required = False
            else:
                self.fields.pop("reason")

    def clean(self):
        data = super().clean()
        if "has_interest" in data and "disclosure" in data:
            if data["has_interest"] and not data["disclosure"]:
                self.add_error("disclosure", "Describe the interest you are disclosing.")
            elif not data["has_interest"] and data["disclosure"]:
                self.add_error(
                    "disclosure", "Choose Yes to disclose an interest or clear the details."
                )
        return data


class StopForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = reason_field(
        label="Reason for stopping",
        help_text="Signatures stay on record. Disclosed interests still need review.",
    )


class ReviewForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    note = forms.CharField(
        label="Review note",
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Record your assessment and any follow-up. You can review this disclosure once.",
    )
