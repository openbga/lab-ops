"""Filters and forms for the supplier register."""

from django import forms

from core.change_reasons import reason_field
from core.forms import GroupedForm, SearchFilter, StyledForm
from nonconformance.forms import RevisionForm, TextAreaField

from .models import Approval, Kind


class SupplierFilter(SearchFilter):
    show = forms.ChoiceField(
        required=False, choices=[("", "Current"), ("retired", "Retired"), ("any", "All")]
    )
    kind = forms.ChoiceField(required=False, choices=[("", "Any kind"), *Kind.choices])
    approval = forms.ChoiceField(required=False, choices=[("", "Any approval"), *Approval.choices])


class SupplierForm(GroupedForm, StyledForm, forms.Form):
    name = forms.CharField(max_length=160)
    kind = forms.ChoiceField(choices=[("", "Choose a kind"), *Kind.choices])
    service = TextAreaField(max_length=1000, widget=forms.Textarea(attrs={"rows": 2}))
    certificate_number = forms.CharField(max_length=100, required=False)
    approval = forms.ChoiceField(choices=Approval.choices, initial=Approval.PENDING)
    evaluated_on = forms.DateField(
        required=False,
        help_text="Required unless the approval is Pending.",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    evaluation_note = TextAreaField(
        label="Evaluation notes",
        max_length=2000,
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    groups = (
        (
            "Supplier details",
            (
                ("name", "col-md-6"),
                ("kind", "col-md-6"),
                ("service", "col-12"),
                ("certificate_number", "col-md-6"),
            ),
        ),
        (
            "Evaluation",
            (("approval", "col-md-6"), ("evaluated_on", "col-md-6"), ("evaluation_note", "col-12")),
        ),
        ("Change", (("reason", "col-12"),)),
    )


class EditForm(SupplierForm, RevisionForm):
    reason = reason_field()


class RetireForm(RevisionForm):
    reason = reason_field(
        help_text="Explain why you are retiring this supplier. Existing agreements stay on record."
    )
