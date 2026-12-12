"""Equipment register filters, details and dated events."""

from django import forms
from django.core.exceptions import PermissionDenied

from core.change_reasons import reason_field
from core.forms import GroupedForm, SearchFilter, StaffChoiceField, StyledForm
from core.lookups import Lookup, RemoteSelect, register, staff_label
from locations.quality import include_current, laboratory_field, laboratory_filter
from nonconformance.forms import RevisionForm, TextAreaField

from . import selectors
from .models import Kind


def _custodians(request):
    actor = selectors.staff(request.user)
    if not selectors.can_manage(actor):
        raise PermissionDenied
    return selectors.people()


register(
    Lookup(
        "equipment-custodians",
        _custodians,
        ("username", "first_name", "last_name"),
        ("first_name", "last_name", "username"),
        label=staff_label,
    )
)


class AssetFilter(SearchFilter):
    show = forms.ChoiceField(
        required=False,
        choices=[("", "Current"), ("overdue", "Overdue"), ("retired", "Retired"), ("any", "All")],
    )
    laboratory = laboratory_filter()


def _date(label, *, required=False, help_text=""):
    return forms.DateField(
        label=label,
        required=required,
        help_text=help_text,
        widget=forms.DateInput(attrs={"type": "date"}),
    )


class AssetForm(GroupedForm, StyledForm, forms.Form):
    kept_fetched = ("custodian",)
    tag = forms.CharField(max_length=64, help_text="Use a unique tag from your organization.")
    name = forms.CharField(max_length=160)
    custodian = StaffChoiceField(
        empty_label="Choose a custodian", widget=RemoteSelect("equipment-custodians")
    )
    laboratory = laboratory_field()
    location = forms.CharField(required=False, max_length=160)
    manufacturer = forms.CharField(required=False, max_length=160)
    model = forms.CharField(required=False, max_length=160)
    serial_number = forms.CharField(required=False, max_length=160)
    calibration_due_on = _date("Calibration due")
    maintenance_due_on = _date("Maintenance due")

    groups = (
        (
            "Equipment details",
            (
                ("tag", "col-md-6"),
                ("name", "col-md-6"),
                ("custodian", "col-12"),
                ("laboratory", "col-md-6"),
                ("location", "col-md-6"),
                ("manufacturer", "col-md-6"),
                ("model", "col-md-6"),
                ("serial_number", "col-12"),
            ),
        ),
        (
            "Next dates",
            (("calibration_due_on", "col-md-6"), ("maintenance_due_on", "col-md-6")),
        ),
        ("Change", (("reason", "col-12"),)),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["custodian"].queryset = selectors.people()
        include_current(self.fields["laboratory"], self.initial.get("laboratory"))


class EditForm(AssetForm, RevisionForm):
    reason = reason_field()


class RetireForm(RevisionForm):
    reason = reason_field(
        help_text=(
            "Explain why you are retiring this item. "
            "Its record will become read-only and its dates will leave Due."
        )
    )


class EventForm(RevisionForm):
    kind = forms.ChoiceField(label="Event type", choices=[("", "Choose a type"), *Kind.choices])
    occurred_on = _date("Event date", required=True)
    note = TextAreaField(
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Include a report reference if you have one.",
    )
    next_due_on = _date(
        "Next due date",
        help_text="This replaces the date for this event type. Leave it blank to clear that date.",
    )


class CorrectForm(EventForm):
    kind = None
    next_due_on = _date(
        "Next due date",
        help_text=(
            "Only the latest event of this type can update the current date. "
            "A date changed separately stays in place."
        ),
    )
    reason = reason_field()
