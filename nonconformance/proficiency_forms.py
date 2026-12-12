"""Inputs for external proficiency events. The services recheck assignments and state."""

from django import forms

from core.change_reasons import reason_field
from core.forms import SearchFilter, StyledForm
from core.lookups import RemoteSelect, staff_label
from locations.quality import include_current, laboratory_field, laboratory_filter

from . import proficiency
from .forms import RevisionForm, SignedRevisionForm, TextAreaField
from .models import Severity


class ProficiencyFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False, choices=[("", "Any status"), *proficiency.STATES.items()]
    )
    assignment = forms.ChoiceField(
        required=False, choices=[("", "Anyone"), ("mine", "Assigned to me")]
    )
    laboratory = laboratory_filter()


class ParticipantChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return staff_label(obj)


class EventForm(StyledForm, forms.Form):
    kept_fetched = ("analyst", "director")

    program = forms.CharField(max_length=160)
    reference = forms.CharField(label="External reference", max_length=100)
    due_on = forms.DateField(
        label="Due date", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
    )
    laboratory = laboratory_field()
    analyst = ParticipantChoice(
        queryset=None,
        empty_label="Choose an analyst",
        widget=RemoteSelect("proficiency-analysts"),
        help_text="Choose the staff member who will confirm participation.",
    )
    director = ParticipantChoice(
        queryset=None,
        empty_label="Choose a director",
        widget=RemoteSelect("proficiency-directors"),
        help_text="Choose a different person with the supervisor or administrator role.",
    )

    def __init__(self, *args, event=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["analyst"].queryset = proficiency.analysts()
        self.fields["director"].queryset = proficiency.directors()
        if event:
            include_current(self.fields["laboratory"], event.laboratory_id)


class CorrectEventForm(EventForm, RevisionForm):
    reason = reason_field(max_length=4000)


class EvaluationForm(RevisionForm):
    score = forms.CharField(
        strip=False,
        max_length=80,
        help_text="Copy the score as supplied by the external program, including any units.",
    )
    acceptable = forms.TypedChoiceField(
        label="Outcome",
        choices=[("true", "Acceptable"), ("false", "Unacceptable")],
        coerce=lambda value: value == "true",
        widget=forms.RadioSelect,
    )
    severity = forms.ChoiceField(
        required=False,
        choices=[("", "Choose a severity"), *Severity.choices],
        help_text="Required for an unacceptable outcome. Saving opens a nonconformance.",
    )
    evaluation = TextAreaField(max_length=4000, widget=forms.Textarea(attrs={"rows": 4}))

    def __init__(self, *args, event, **kwargs):
        super().__init__(*args, **kwargs)
        if event.nonconformance_id:
            del self.fields["severity"]
        if event.acceptable is not None:
            self.fields["reason"] = reason_field(max_length=4000)

    def clean(self):
        data = super().clean()
        if "severity" in data and data.get("acceptable") is False and not data["severity"]:
            self.add_error("severity", "Choose a severity for the new nonconformance.")
        return data


class AnalystForm(SignedRevisionForm):
    history_family = "proficiency"
    signing_kind = "proficiency_analyst"


class DirectorForm(SignedRevisionForm):
    history_family = "proficiency"
    signing_kind = "proficiency_director"
