"""Checklist schedules and the separate actions on one dated run."""

from django import forms

from core.change_reasons import reason_field
from core.forms import GroupedForm, SearchFilter, StaffChoiceField, StyledForm
from core.lookups import Lookup, RemoteSelect, register, staff_label
from core.modules import is_enabled, require_enabled
from core.signing_forms import SigningForm
from locations.quality import laboratory_field, laboratory_filter
from nonconformance.forms import RevisionForm, TextAreaField

from . import selectors, signing
from .models import Frequency, Outcome


def _people(request):
    selectors.require_manager(request.user)
    return selectors.people()


def _teams(request):
    selectors.require_manager(request.user)
    return selectors.teams()


def _documents(request):
    selectors.require_manager(request.user)
    require_enabled("documents")
    return selectors.documents(request.user)


def _document_label(document):
    suffix = " (retired)" if document.retired_on else ""
    return f"{document.number} · {document.title}{suffix}"


register(
    Lookup(
        "checklist-people",
        _people,
        ("username", "first_name", "last_name"),
        ("first_name", "last_name", "username"),
        label=staff_label,
    )
)
register(Lookup("checklist-teams", _teams, ("name",), ("name", "pk")))
register(
    Lookup(
        "checklist-documents",
        _documents,
        ("number", "title"),
        ("number", "pk"),
        label=_document_label,
    )
)


class RunFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False,
        choices=[
            ("", "All statuses"),
            ("open", "Open"),
            ("signed", "Signed"),
            ("cancelled", "Cancelled"),
        ],
    )
    laboratory = laboratory_filter()


class TemplateFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False,
        choices=[("", "All statuses"), ("active", "Active"), ("retired", "Retired")],
    )
    frequency = forms.ChoiceField(
        required=False, choices=[("", "All frequencies"), *Frequency.choices]
    )
    laboratory = laboratory_filter()


class PersonChoice(StaffChoiceField):
    def label_from_instance(self, obj):
        return staff_label(obj)


class DocumentChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return _document_label(obj)


class TemplateForm(GroupedForm, StyledForm, forms.Form):
    kept_fetched = ("person", "team", "document")
    title = forms.CharField(max_length=160)
    items = TextAreaField(
        widget=forms.Textarea(attrs={"rows": 5}),
        max_length=20100,
        help_text="Enter one item per line in the order staff should see them. "
        "Use up to 100 distinct items of 200 characters each.",
    )
    frequency = forms.ChoiceField(choices=Frequency.choices)
    first_due_on = forms.DateField(
        label="First due date",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        help_text="Use a past date to include missed runs.",
    )
    person = PersonChoice(
        label="Staff member",
        required=False,
        empty_label="Choose a staff member",
        widget=RemoteSelect("checklist-people"),
        help_text="Choose one staff member or one team.",
    )
    team = forms.ModelChoiceField(
        queryset=None,
        required=False,
        empty_label="Choose a team",
        widget=RemoteSelect("checklist-teams"),
    )
    laboratory = laboratory_field()
    document = DocumentChoice(
        label="Controlled document",
        queryset=None,
        required=False,
        empty_label="No document",
        widget=RemoteSelect("checklist-documents"),
        help_text="Only staff who can read the document will see the link.",
    )
    groups = (
        ("Checklist", (("title", "col-12"), ("items", "col-12"), ("document", "col-12"))),
        ("Schedule", (("frequency", "col-md-6"), ("first_due_on", "col-md-6"))),
        ("Assignment", (("person", "col-md-6"), ("team", "col-md-6"), ("laboratory", "col-12"))),
    )

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["person"].queryset = selectors.people()
        self.fields["team"].queryset = selectors.teams()
        if is_enabled("documents"):
            self.fields["document"].queryset = selectors.documents(actor)
        else:
            self.fields.pop("document")

    def clean_items(self):
        return [line.strip() for line in self.cleaned_data["items"].split("\n") if line.strip()]

    def clean(self):
        data = super().clean()
        if "document" not in self.fields and self.data.get("document"):
            raise forms.ValidationError(
                "Controlled documents are unavailable. Review the template again."
            )
        if "person" in data and "team" in data and bool(data["person"]) == bool(data["team"]):
            self.add_error("person", "Choose one staff member or one team.")
        return data


class ResultForm(RevisionForm):
    outcome = forms.ChoiceField(
        label="Result",
        choices=Outcome.choices,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )
    comment = TextAreaField(
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Explain a failed or not applicable result. A comment is optional for Done.",
    )


class CorrectionForm(ResultForm):
    reason = reason_field(label="Reason for correction")


class RetireForm(RevisionForm):
    reason = reason_field(
        label="Reason for retiring",
        help_text="Retiring stops new runs. Existing runs keep their current status.",
    )


class CancelForm(RevisionForm):
    reason = reason_field(
        label="Reason for cancelling",
        help_text="Cancelling closes this run and keeps its results. The schedule stays unchanged.",
    )


class SignForm(SigningForm):
    signing_kind = signing.KIND
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    shown_digest = forms.CharField(widget=forms.HiddenInput, min_length=64, max_length=64)
