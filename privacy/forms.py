"""Filters and action fields for the privacy desk."""

from django import forms
from django.db import models

from core.forms import SearchFilter, StyledForm

from . import selectors
from .models import CheckKind, CheckMethod, RequestKind


class RequestStage(models.TextChoices):
    UNREGISTERED = "unregistered", "Needs registration"
    OPEN = "open", "Awaiting decision"
    DECIDED = "decided", "Awaiting notification"
    NOTIFIED = "notified", "Notified"


class RequestFilter(SearchFilter):
    kind = forms.ChoiceField(
        required=False, label="Request type", choices=[("", "All types"), *RequestKind.choices]
    )
    stage = forms.ChoiceField(
        required=False, label="Stage", choices=[("", "All stages"), *RequestStage.choices]
    )


def _date(label):
    return forms.DateField(
        label=label,
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )


def _note(label, help_text=""):
    return forms.CharField(
        label=label, max_length=500, help_text=help_text, widget=forms.Textarea(attrs={"rows": 3})
    )


class RevisionForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)


class RegisterForm(RevisionForm):
    received_on = _date("Date received")
    period_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class ExtendForm(RevisionForm):
    extended_to = _date("Revised due date")
    extension_reason = _note("Reason for extension")


class DecisionForm(RevisionForm):
    decision = _note("Decision")


class NotifyForm(RevisionForm):
    notified_on = _date("Date person notified")


class CorrectForm(RevisionForm):
    received_on = _date("Date received")
    extended_to = _date("Revised due date")
    extension_reason = _note("Reason for extension")
    decision = _note("Decision")
    notified_on = _date("Date person notified")
    reason = _note("Reason for correction")

    def __init__(self, data, *, record):
        values = {
            name: getattr(record, name)
            for name in (
                "received_on",
                "extended_to",
                "extension_reason",
                "decision",
                "notified_on",
            )
        }
        super().__init__(data, initial={**values, "expected_revision": record.revision})
        for name, value in values.items():
            if value in (None, ""):
                del self.fields[name]

    def arguments(self):
        return {
            "extended_to": None,
            "extension_reason": "",
            "decision": "",
            "notified_on": None,
            **self.cleaned_data,
        }


class VerificationForm(RevisionForm):
    identity = forms.ModelChoiceField(
        queryset=CheckMethod.objects.none(), label="Identity check", empty_label="Choose a method"
    )
    authority = forms.ModelChoiceField(
        queryset=CheckMethod.objects.none(), label="Authority check", empty_label="Choose a method"
    )
    reason = _note("Reason for correction")

    def __init__(self, data, *, actor, ticket, previous=None):
        initial = {"expected_revision": ticket.revision}
        if previous:
            initial.update(identity=previous.identity_id, authority=previous.authority_id)
        super().__init__(data, initial=initial)
        self.fields["identity"].queryset = selectors.methods(actor, kind=CheckKind.IDENTITY)
        self.fields["authority"].queryset = selectors.methods(actor, kind=CheckKind.AUTHORITY)
        if not previous:
            del self.fields["reason"]

    def arguments(self):
        return {
            "expected_revision": self.cleaned_data["expected_revision"],
            "identity_id": self.cleaned_data["identity"].pk,
            "authority_id": self.cleaned_data["authority"].pk,
            "reason": self.cleaned_data.get("reason", ""),
        }


class PeriodForm(RevisionForm):
    days = forms.IntegerField(
        min_value=1,
        max_value=32767,
        label="Response period",
        widget=forms.NumberInput(attrs={"unit": "calendar days"}),
    )
    reason = _note("Reason", "Describe the change to the laboratory's response period.")


class MethodForm(StyledForm, forms.Form):
    kind = forms.ChoiceField(
        label="Check type", choices=[("", "Choose a type"), *CheckKind.choices]
    )
    name = forms.CharField(label="Method name", max_length=120)


class MethodActiveForm(RevisionForm):
    reason = _note("Reason", "Describe the change to the laboratory's method list.")
