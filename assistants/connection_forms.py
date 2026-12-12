"""Choices shown to a person connecting an assistant or ending someone else's connection."""

from django import forms

from accounts.confirmation import ConfirmIdentity
from core.forms import StyledForm
from core.lab_profile_forms import GroupedForm

from .models import OPTIONAL_CLASSES, Disclosure


class ConsentForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    approval = forms.CharField(widget=forms.HiddenInput)
    text = forms.BooleanField(
        label=Disclosure.TEXT.label,
        required=False,
        help_text="This can include subjects, replies, notes and answers on forms.",
    )
    links = forms.BooleanField(label=Disclosure.LINKS.label, required=False)
    contacts = forms.BooleanField(label=Disclosure.CONTACTS.label, required=False)
    patient = forms.BooleanField(
        label="Allow patient information for this connection",
        required=False,
        help_text=(
            "Allow a named patient answer or person-level key from a ticket you can open. "
            "Each request can return one value. Emergency access does not apply."
        ),
    )

    def __init__(self, *args, offer, **kwargs):
        super().__init__(*args, **kwargs)
        self.groups = []
        optional = []
        for field in OPTIONAL_CLASSES:
            if field in offer.classes:
                optional.append(field)
            else:
                del self.fields[field]
        if optional:
            self.groups.append(("Additional fields (optional)", optional))
        if offer.patient:
            self.groups.append(("Patient information (optional)", ["patient"]))
        else:
            del self.fields["patient"]

    def approved_classes(self):
        return [
            Disclosure.FACTS,
            *(name for name in OPTIONAL_CLASSES if self.cleaned_data.get(name)),
        ]


class EndConnectionForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Explain why this connection must end. Leave out patient information.",
    )
    groups = (("End access", ["reason"]),)
