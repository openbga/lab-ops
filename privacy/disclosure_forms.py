"""The worker chooses whether this disclosure concerns the ticket's current person."""

from django import forms

from core.forms import SearchFilter

from .forms import RevisionForm, _date, _note


class DisclosureFilter(SearchFilter):
    entries = forms.ChoiceField(
        required=False,
        label="Disclosures",
        choices=[("", "All tickets"), ("yes", "With disclosures"), ("no", "Without disclosures")],
    )
    linked = forms.ChoiceField(
        required=False,
        label="Person link",
        choices=[("", "All tickets"), ("yes", "Current link"), ("no", "No current link")],
    )


class DisclosureForm(RevisionForm):
    person_id = forms.TypedChoiceField(
        label="Record on",
        coerce=lambda value: None if value == "ticket" else int(value),
        help_text="Only disclosures recorded on a person link can appear in an accounting.",
        error_messages={"invalid_choice": "Check the current person link and choose again."},
    )
    link_revision = forms.IntegerField(required=False, min_value=1, widget=forms.HiddenInput)
    disclosed_on = _date("Date disclosed")
    recipient = forms.CharField(label="Recipient", max_length=200)
    address = forms.CharField(
        label="Recipient address",
        required=False,
        max_length=500,
        help_text="Enter the address if known.",
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    description = _note("Information disclosed", "Briefly describe what the recipient received.")
    purpose = forms.CharField(
        required=False,
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="Enter the purpose or give a request reference below.",
    )
    request_reference = forms.CharField(label="Request reference", required=False, max_length=200)
    reason = _note("Reason for correction")

    def __init__(self, data, *, ticket, person, previous):
        values = {"expected_revision": ticket.revision}
        choices = [("ticket", "Ticket only")]
        if person:
            values["link_revision"] = person.link.revision
            choices.append((str(person.pk), f"{person.link.display_label} · {person.link.system}"))
        else:
            values["person_id"] = "ticket"
        if previous:
            for name in (
                "disclosed_on",
                "recipient",
                "address",
                "description",
                "purpose",
                "request_reference",
            ):
                values[name] = getattr(previous, name)
            values["person_id"] = previous.person_id or "ticket"
            if previous.person_id and previous.person.removed_at:
                values["person_id"] = ""
        super().__init__(data, initial=values)
        if not previous:
            self.fields.pop("reason")
        if person or values.get("person_id") == "":
            choices.insert(0, ("", "Choose where to record this disclosure"))
        self.fields["person_id"].choices = choices


class AccountingForm(RevisionForm):
    person_id = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    link_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    start = _date("From")
    end = _date("Through")
