"""Training forms and scoped choices for people and controlled document versions."""

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.forms import BaseFormSet, formset_factory

from core.forms import REASON_HELP, GroupedForm, SearchFilter, StyledForm
from core.ids import whole_number
from core.lookups import Lookup, RemoteSelect, register, staff_label
from core.modules import is_enabled
from documents.models import Version

from . import selectors
from .models import MAX_ATTENDEES, TrainingType
from .personnel import selectors as personnel


def _version_label(version):
    return f"{version.document.number} · version {version.label} · {version.document.title}"


register(
    Lookup(
        "training-attendees",
        lambda request: selectors.staff(request.user),
        ("first_name", "last_name", "username"),
        ("last_name", "first_name", "username", "pk"),
        label=staff_label,
    )
)
register(
    Lookup(
        "training-versions",
        lambda request: selectors.versions(request.user),
        ("document__number", "document__title", "label"),
        ("document__number", "-effective_from", "pk"),
        label=_version_label,
    )
)


def _managed_staff_member(request):
    identifiers = request.GET.getlist("person")
    person_id = whole_number(identifiers[0]) if len(identifiers) == 1 else None
    if not person_id:
        raise PermissionDenied
    person = personnel.require_person(request.user, person_id, manage=True)
    if not personnel.active_staff().filter(pk=person.pk).exists():
        raise PermissionDenied
    return person


def _supervisor_choices(request):
    if not personnel.can_admin(request.user):
        raise PermissionDenied
    return personnel.supervisors().exclude(pk=_managed_staff_member(request).pk)


register(
    Lookup(
        "personnel-supervisors",
        _supervisor_choices,
        ("first_name", "last_name", "username"),
        ("last_name", "first_name", "username", "pk"),
        label=staff_label,
    )
)
register(
    Lookup(
        "personnel-positions",
        lambda request: personnel.versions(request.user, _managed_staff_member(request)),
        ("document__number", "document__title", "label"),
        ("document__number", "-effective_from", "pk"),
        label=_version_label,
    )
)


class TrainingFilter(SearchFilter):
    kind = forms.ChoiceField(
        required=False, label="Type", choices=[("", "Any type"), *TrainingType.choices]
    )
    review = forms.ChoiceField(
        required=False,
        label="Review status",
        choices=[("", "Any status"), ("pending", "Awaiting review"), ("reviewed", "Reviewed")],
    )


class HistoryFilter(SearchFilter):
    kind = forms.ChoiceField(
        required=False,
        label="Entry type",
        choices=[
            ("", "All entries"),
            ("Training", "Training"),
            ("Acknowledgement", "Acknowledgement"),
        ],
    )


class VersionChoice(forms.ModelChoiceField):
    def label_from_instance(self, version):
        return _version_label(version)


class AttendeeChoice(forms.ModelChoiceField):
    def label_from_instance(self, person):
        if person.pk in self.frozen_names:
            return f"{self.frozen_names[person.pk]} ({person.get_username()})"
        return staff_label(person)


class NotesField(forms.CharField):
    def __init__(self, **kwargs):
        kwargs.setdefault("max_length", 2000)
        kwargs.setdefault("widget", forms.Textarea(attrs={"rows": 3}))
        super().__init__(**kwargs)

    def to_python(self, value):
        return super().to_python(value).replace("\r\n", "\n").replace("\r", "\n")


class TrainingForm(GroupedForm, StyledForm, forms.Form):
    kind = forms.ChoiceField(label="Type", choices=TrainingType.choices)
    topic = forms.CharField(max_length=200, required=False)
    version = VersionChoice(
        label="Document version",
        queryset=Version.objects.none(),
        required=False,
        widget=RemoteSelect("training-versions"),
        empty_label="No document version",
        help_text="Use a version that was in effect on the completion date.",
    )
    completed_on = forms.DateField(
        label="Completed on", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
    )
    method = forms.CharField(max_length=150)
    trainer = forms.CharField(max_length=300)
    expires_on = forms.DateField(
        label="Expires on",
        required=False,
        help_text="Set a date or a repeat interval, or leave both blank.",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    repeat_months = forms.IntegerField(
        label="Repeat interval",
        min_value=1,
        max_value=1200,
        required=False,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "unit": "months"}),
        help_text="Whole months from the completion date.",
    )
    summary = NotesField(
        required=False,
        help_text="Required for bloodborne pathogens, privacy and security awareness.",
    )
    trainer_qualifications = NotesField(
        label="Trainer qualifications", required=False, help_text="For bloodborne pathogens."
    )
    materials = NotesField(
        label="Materials",
        required=False,
        help_text="Description or location of the materials for hazardous materials shipping.",
    )
    trainer_address = NotesField(
        label="Trainer address", required=False, help_text="For hazardous materials shipping."
    )
    certification = NotesField(
        label="Training and testing statement",
        required=False,
        help_text=("For shipping. Record that each named attendee was trained and tested."),
    )

    groups = (
        (
            "Training details",
            (
                ("kind", "col-sm-6"),
                ("completed_on", "col-sm-6"),
                ("topic", "col-sm-6"),
                ("version", "col-sm-6"),
                ("method", "col-sm-6"),
                ("trainer", "col-sm-6"),
                ("summary", "col-12"),
            ),
        ),
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        if is_enabled("documents"):
            self.fields["version"].queryset = selectors.versions(user)
            self.fields["topic"].help_text = "Enter a topic, choose a document version, or do both."
        else:
            self.fields.pop("version")
            self.fields["topic"].required = True

    def clean(self):
        data = super().clean()
        if "version" not in self.fields and self.data.get("version"):
            self.add_error(
                None, "Controlled documents are off. Turn them on to use a document version."
            )
        return data


class CorrectionForm(TrainingForm):
    reason = NotesField(label="Correction reason", help_text=REASON_HELP)
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    groups = (("Correction", (("reason", "col-12"),)), *TrainingForm.groups)


class ReviewForm(StyledForm, forms.Form):
    note = NotesField(label="Review note")
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class AttendanceForm(StyledForm, forms.Form):
    person = AttendeeChoice(
        label="Staff member",
        queryset=get_user_model().objects.none(),
        required=False,
        widget=RemoteSelect("training-attendees"),
        empty_label="Select staff",
    )
    job_title = forms.CharField(
        required=False, max_length=150, help_text="Required for bloodborne pathogens."
    )

    def __init__(self, *args, people, frozen_names, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["person"].queryset = people
        self.fields["person"].frozen_names = frozen_names

    def clean(self):
        data = super().clean()
        if data.get("job_title") and not data.get("person") and "person" not in self.errors:
            self.add_error("person", "Choose the staff member whose job title this is.")
        return data


class BaseAttendanceFormSet(BaseFormSet):
    def __init__(self, *args, kind, **kwargs):
        super().__init__(*args, **kwargs)
        self.kind = kind

    def clean(self):
        if any(self.errors):
            return
        people = set()
        for row in self.forms:
            person = row.cleaned_data.get("person")
            if person is None:
                continue
            if person.pk in people:
                row.add_error("person", "This person is already listed above.")
            if self.kind == TrainingType.BLOODBORNE and not row.cleaned_data.get("job_title"):
                row.add_error("job_title", "Enter this person's job title.")
            if (
                self.kind
                and self.kind != TrainingType.BLOODBORNE
                and row.cleaned_data.get("job_title")
            ):
                row.add_error("job_title", "Leave the job title blank for this training type.")
            people.add(person.pk)
        if not people:
            raise forms.ValidationError("Choose at least one staff member.")

    def record_values(self):
        rows = [data for data in self.cleaned_data if data.get("person")]
        return {
            "attendees": [row["person"] for row in rows],
            "job_titles": {row["person"].pk: row["job_title"] for row in rows if row["job_title"]},
        }


AttendanceFormSet = formset_factory(
    AttendanceForm,
    formset=BaseAttendanceFormSet,
    extra=0,
    min_num=1,
    max_num=MAX_ATTENDEES,
    validate_max=True,
    absolute_max=MAX_ATTENDEES,
)
