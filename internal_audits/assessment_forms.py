"""Input for recording external visits and following up their findings."""

from django import forms

from core.change_reasons import reason_field
from core.forms import SearchFilter, StaffChoiceField, StyledForm
from core.lookups import RemoteSelect, role_holders
from locations import quality
from nonconformance.forms import RevisionForm

from .forms import _text
from .models import ExternalAssessment


class AssessmentFilter(SearchFilter):
    show = forms.ChoiceField(
        required=False,
        choices=[
            ("", "All assessments"),
            ("open", "Open findings"),
            ("overdue", "Overdue findings"),
        ],
    )
    kind = forms.ChoiceField(
        required=False,
        label="Type",
        choices=[("", "Any type"), *ExternalAssessment.Kind.choices],
    )
    laboratory = quality.laboratory_filter()


class AssessmentForm(StyledForm, forms.Form):
    kind = forms.ChoiceField(
        label="Type", choices=[("", "Choose a type"), *ExternalAssessment.Kind.choices]
    )
    body = forms.CharField(label="Assessing body", max_length=160)
    visited_on = forms.DateField(label="Visit date", widget=forms.DateInput(attrs={"type": "date"}))
    laboratory = quality.laboratory_field()


class EditAssessmentForm(AssessmentForm, RevisionForm):
    reason = reason_field()
    field_order = ("kind", "body", "visited_on", "laboratory", "reason", "expected_revision")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        quality.include_current(self.fields["laboratory"], self.initial.get("laboratory"))


class ExternalFindingForm(RevisionForm):
    kept_fetched = ("owner",)

    reference = forms.CharField(max_length=80, help_text="The assessing body's finding reference.")
    statement = _text("Finding", rows=4)
    due_on = forms.DateField(label="Due date", widget=forms.DateInput(attrs={"type": "date"}))
    owner = StaffChoiceField(
        label="Owner",
        empty_label="Choose an owner",
        widget=RemoteSelect("external-assessment-owners"),
    )
    plan = _text("Response plan", rows=4)
    reason = reason_field()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = role_holders()


class CompleteFindingForm(RevisionForm):
    completion_note = _text(
        "Completion note", rows=4, help_text="Record how the finding was addressed."
    )
    reason = reason_field()


class WithdrawFindingForm(RevisionForm):
    reason = reason_field(max_length=1000)


class RemoveLinkForm(RevisionForm):
    reason = reason_field()
