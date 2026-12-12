"""Entry forms for competency assessments and task authorizations."""

from django import forms
from django.contrib.auth import get_user_model
from django.forms import BaseFormSet, formset_factory

from core.forms import REASON_HELP, GroupedForm, SearchFilter, StaffChoiceField, StyledForm
from core.lookups import RemoteSelect, staff_label
from training.forms import NotesField
from training.selectors import staff

from .models import MAX_ELEMENTS, Outcome

ASSESSMENT = "assessment"
AUTHORIZATION = "authorization"
RECORD_TYPES = ((ASSESSMENT, "Assessment"), (AUTHORIZATION, "Task authorization"))


class RegisterFilter(SearchFilter):
    kind = forms.ChoiceField(
        label="Type", choices=[("", "Any type"), *RECORD_TYPES], required=False
    )
    person = forms.ModelChoiceField(
        label="Staff member",
        queryset=get_user_model().objects.none(),
        required=False,
        widget=forms.HiddenInput,
    )
    sort = forms.CharField(required=False, widget=forms.HiddenInput)
    per_page = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, people, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["person"].queryset = people


def _date(label):
    return forms.DateField(
        label=label, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
    )


class PersonChoice(StaffChoiceField):
    def __init__(self):
        super().__init__(
            label="Staff member",
            widget=RemoteSelect("training-attendees"),
            empty_label="Select staff",
        )

    def label_from_instance(self, person):
        return staff_label(person)


class IdentityForm:
    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["person"].queryset = staff(user)


class RevisionForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class AssessmentForm(GroupedForm, StyledForm, forms.Form):
    assessed_on = _date("Assessment date")
    assessor = forms.CharField(label="Assessor name", max_length=300)
    assessor_role = forms.CharField(max_length=150)
    outcome = forms.ChoiceField(choices=[("", "Select outcome"), *Outcome.choices])
    repeat_months = forms.IntegerField(
        label="Repeat interval",
        min_value=1,
        max_value=1200,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "unit": "months"}),
        help_text="Whole months from the assessment date.",
    )
    note = NotesField(required=False)

    groups = (
        (
            "Assessment details",
            (
                ("person", "col-sm-6"),
                ("area", "col-sm-6"),
                ("assessed_on", "col-sm-6"),
                ("assessor", "col-sm-6"),
                ("assessor_role", "col-sm-6"),
                ("outcome", "col-sm-6"),
                ("repeat_months", "col-sm-6"),
                ("note", "col-12"),
            ),
        ),
    )


class RecordAssessmentForm(IdentityForm, AssessmentForm):
    person = PersonChoice()
    area = forms.CharField(max_length=200)


class ReassessmentForm(AssessmentForm, RevisionForm):
    pass


class CorrectionForm(ReassessmentForm):
    reason = NotesField(label="Correction reason", help_text=REASON_HELP)
    groups = (("Correction", (("reason", "col-12"),)), *AssessmentForm.groups)


class VoidForm(RevisionForm):
    reason = NotesField(label="Void reason", help_text=REASON_HELP)


class ElementForm(StyledForm, forms.Form):
    name = forms.CharField(label="Element", max_length=200)
    assessed_on = _date("Date")
    method = forms.CharField(max_length=150)


class BaseElementFormSet(BaseFormSet):
    deletion_widget = forms.CheckboxInput(attrs={"class": "form-check-input"})

    def add_fields(self, form, index):
        super().add_fields(form, index)
        form.fields["DELETE"].label = "Remove element"

    def clean(self):
        if any(self.errors):
            return
        names = set()
        for row in self.forms:
            data = row.cleaned_data
            if not data.get("name") or data.get("DELETE"):
                continue
            name = data["name"].casefold()
            if name in names:
                row.add_error("name", "This element is already listed above.")
            names.add(name)

    def record_values(self):
        return [
            {name: data[name] for name in ElementForm.base_fields}
            for data in self.cleaned_data
            if data.get("name") and not data.get("DELETE")
        ]


ElementFormSet = formset_factory(
    ElementForm,
    formset=BaseElementFormSet,
    extra=0,
    min_num=1,
    validate_min=True,
    max_num=MAX_ELEMENTS,
    validate_max=True,
    absolute_max=MAX_ELEMENTS,
    can_delete=True,
)


class GrantForm(GroupedForm, StyledForm, forms.Form):
    authorizer = forms.CharField(label="Authorizer name", max_length=300)
    granted_on = _date("Grant date")
    note = NotesField(required=False)
    groups = (
        (
            "Authorization details",
            (
                ("person", "col-sm-6"),
                ("task", "col-sm-6"),
                ("authorizer", "col-sm-6"),
                ("granted_on", "col-sm-6"),
                ("note", "col-12"),
            ),
        ),
    )


class FirstGrantForm(IdentityForm, GrantForm):
    person = PersonChoice()
    task = forms.CharField(label="Task or area", max_length=200)


class RegrantForm(GrantForm, RevisionForm):
    pass


class WithdrawForm(RevisionForm):
    withdrawn_by = forms.CharField(max_length=300)
    withdrawn_on = _date("Withdrawal date")
    reason = NotesField(label="Withdrawal reason", help_text=REASON_HELP)
