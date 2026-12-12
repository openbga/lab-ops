"""Choices shown to a person connecting an assistant or ending someone else's connection."""

from django import forms

from accounts.confirmation import ConfirmIdentity
from core.forms import StyledForm
from core.lab_profile_forms import GroupedForm

from .models import OPTIONAL_CLASSES, DeskAction, Disclosure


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

    add_internal_note = forms.BooleanField(
        label=DeskAction.NOTE.label,
        required=False,
        help_text="Add a staff-only note to a ticket you can open, even if the ticket is closed.",
    )
    take_ticket = forms.BooleanField(
        label=DeskAction.TAKE.label,
        required=False,
        help_text="Assign a ticket on your team to you, even if someone else has it now.",
    )
    portal_reply = forms.BooleanField(
        label=DeskAction.REPLY.label,
        required=False,
        help_text=(
            "Send a reply that the laboratory and others with access to the ticket can read. "
            "If a reply would reopen the ticket, you must use the portal."
        ),
    )
    log_ticket = forms.BooleanField(
        label=DeskAction.LOG.label,
        required=False,
        help_text=(
            "See available ticket categories and their routing choices. If this connection "
            "includes client organization look-ups, the assistant can also see site IDs. Open "
            "a ticket for a client organization with a staff-only first note. Portal users "
            "with access to the ticket can see its subject."
        ),
    )
    portal_raise_ticket = forms.BooleanField(
        label=DeskAction.RAISE.label,
        required=False,
        help_text=(
            "See form IDs in your service menu, fields without a patient mark and their answer "
            "choices, and available sites. Send a new ticket and its answers to the laboratory. "
            "People with access to the ticket can read its first message."
        ),
    )

    def __init__(self, *args, offer, **kwargs):
        super().__init__(*args, **kwargs)
        self.groups = []
        for field in DeskAction:
            if field not in offer.actions:
                del self.fields[field]
        if offer.actions:
            self.groups.append(("Ticket actions (optional)", offer.actions))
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

    def approved_actions(self):
        return [action for action in DeskAction if self.cleaned_data.get(action)]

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
