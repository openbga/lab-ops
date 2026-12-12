"""Staff input for assessing changes and keeping the software review record."""

from django import forms

from core.change_reasons import reason_field
from core.forms import SearchFilter, StyledForm

from .register_forms import NoteField, VersionForm
from .signing_forms import SoftwareSigningForm


class ReviewFilter(SearchFilter):
    due = forms.ChoiceField(
        required=False,
        label="Due date",
        choices=[("", "All dates"), ("overdue", "Overdue"), ("soon", "Today or next 30 days")],
    )
    mine = forms.ChoiceField(
        required=False, label="Owner", choices=[("", "Any owner"), ("1", "Owned by me")]
    )


class HistoryForm(StyledForm, forms.Form):
    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class ChangeForm(HistoryForm):
    changes = NoteField(
        label="What is changing",
        help_text="Compare with the last approved version. Include any supplier release details.",
    )
    effect = NoteField(
        label="Effect on use",
        help_text="Which functions does the laboratory use and how are they affected?",
    )
    supplier_release = forms.BooleanField(
        label="Supplier applied the release",
        required=False,
        help_text="Include releases the laboratory could not choose or defer.",
    )
    reason = reason_field(help_text="Explain why the laboratory is recording this change.")


class WaiveForm(HistoryForm):
    reason = reason_field(help_text="Why does this change need no further validation?")


class ValidateForm(VersionForm):
    reason = reason_field(help_text="Why does the change need validation?")
    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    groups = (("Decision", (("reason", "col-12"),)), *VersionForm.groups[1:])


class LinkForm(HistoryForm):
    number = forms.CharField(
        label="Nonconformance number",
        max_length=20,
        help_text="Enter the full number, such as NC-000123.",
    )
    note = NoteField(
        label="Connection to the system",
        help_text="Explain why this nonconformance belongs here. Leave out patient information.",
    )


class UnlinkForm(HistoryForm):
    reason = reason_field(help_text="Explain why this link should be removed.")


class IntervalForm(HistoryForm):
    review_months = forms.IntegerField(
        label="Review interval",
        required=False,
        min_value=1,
        max_value=32767,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "unit": "months"}),
        help_text="Whole months from last review or first approval. Blank stops scheduling.",
    )
    reason = reason_field(help_text="Why are you setting or changing the schedule?")


class RetireForm(HistoryForm):
    reason = reason_field(help_text="Why is the laboratory retiring this system?")
    records_location = NoteField(
        label="Records location",
        help_text="Where can staff continue to read its records? Leave out access credentials.",
    )


class ReviewForm(SoftwareSigningForm):
    signing_kind = "eval_review"
    password_help = "Enter your password to sign this permanent review."
    password_required = "Enter your password to sign this review."
    conclusion = NoteField(
        help_text="Explain the findings, your conclusion, and any limits or follow-up."
    )
