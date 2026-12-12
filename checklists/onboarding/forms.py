"""Client-specific onboarding steps, assignments and results."""

from django import forms
from django.http import Http404

from clients.permissions import require_client_manager
from core.change_reasons import reason_field
from core.forms import GroupedForm, SearchFilter
from core.lookups import Lookup, RemoteSelect, register, staff_label
from core.modules import require_enabled
from nonconformance.forms import RevisionForm, TextAreaField

from ..forms import PersonChoice
from . import selectors
from .models import Purpose, StepOutcome


def _assignees(request):
    require_enabled("checklists")
    require_client_manager(request.user)
    try:
        pk = int(request.GET.get("client", ""))
    except ValueError:
        raise Http404 from None
    client = selectors.client_for(request.user, pk)
    return selectors.people(request.user, client)


register(
    Lookup(
        "onboarding-assignees",
        _assignees,
        ("username", "first_name", "last_name"),
        ("first_name", "last_name", "username"),
        label=staff_label,
    )
)


class AssigneePicker(RemoteSelect):
    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs["data-vr-lookup"] += f"?client={self.client_id}"
        return attrs


class RunFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False,
        choices=[
            ("", "All statuses"),
            ("open", "Open"),
            ("finished", "Finished"),
            ("cancelled", "Cancelled"),
        ],
    )
    purpose = forms.ChoiceField(required=False, choices=[("", "All purposes"), *Purpose.choices])


class AssignmentForm(RevisionForm):
    kept_fetched = ("assignee",)
    assignee = PersonChoice(
        label="Assigned to",
        empty_label="Choose a staff member",
        widget=AssigneePicker("onboarding-assignees"),
    )
    due_on = forms.DateField(
        label="Due date", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
    )

    def __init__(self, *args, actor, client, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["assignee"]
        field.widget.client_id = client.pk
        field.queryset = selectors.people(actor, client)


class StartForm(GroupedForm, AssignmentForm):
    field_order = ("title", "purpose", "labels", "assignee", "due_on")
    title = forms.CharField(max_length=160)
    purpose = forms.ChoiceField(choices=Purpose.choices, initial=Purpose.SETUP)
    labels = TextAreaField(
        label="Steps",
        widget=forms.Textarea(attrs={"rows": 5}),
        max_length=6030,
        help_text="Enter up to 30 different steps in order, one per line. "
        "Use up to 200 characters per step. You cannot change the steps after you start.",
    )
    groups = (
        ("Checklist", (("title", "col-12"), ("purpose", "col-12"), ("labels", "col-12"))),
        ("Assignment for all steps", (("assignee", "col-md-6"), ("due_on", "col-md-6"))),
    )

    def clean_labels(self):
        return self.cleaned_data["labels"].split("\n")


class ChangeAssignmentForm(AssignmentForm):
    reason = reason_field(label="Reason for change")


class ResultForm(RevisionForm):
    outcome = forms.ChoiceField(
        label="Result",
        choices=StepOutcome.choices,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )
    comment = TextAreaField(
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Explain why a step is not applicable. A comment is optional for Done.",
    )


class CorrectionForm(ResultForm):
    reason = reason_field(label="Reason for correction")


class CancelForm(RevisionForm):
    reason = reason_field(
        label="Reason for cancelling",
        help_text="Cancelling closes this checklist and keeps the results already recorded.",
    )
