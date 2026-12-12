"""Bind the decision to the receiver the administrator reviewed."""

from django import forms
from django.utils.crypto import constant_time_compare, salted_hmac

from inbound.admin_forms import ReasonForm

from .models import Event


class WebhookForm(ReasonForm):
    events = forms.MultipleChoiceField(
        choices=Event.choices,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text=(
            "Only new events are sent. Ticket notices follow the connection's access policy. "
            "Quality notices cover nonconformances this system opened and their linked CAPAs."
        ),
    )
    original_state = forms.CharField(widget=forms.HiddenInput)
    field_order = ("events", "reason", "original_state")

    def __init__(self, data, *, connection, destination, url, subscription, stop):
        self.revision = subscription.revision if subscription else 0
        # The deployment can replace the URL without changing a database row.
        state = (connection.pk, destination, url, self.revision, stop)
        token = salted_hmac("webhooks.receiver", repr(state), algorithm="sha256").hexdigest()
        super().__init__(
            data,
            initial={
                "events": subscription.events if subscription else [],
                "original_state": token,
            },
        )
        if stop:
            del self.fields["events"]

    def clean(self):
        data = super().clean()
        if not constant_time_compare(
            data.get("original_state", ""), self.initial["original_state"]
        ):
            raise forms.ValidationError(
                "The webhook or its address changed. Reopen the form to review the receiver."
            )
        return data
