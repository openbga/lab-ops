"""Client decisions and requests for approval of a change."""

from django import forms

from desk.forms import RevisionForm

from .runtime_models import Outcome


class ClientDecisionForm(RevisionForm):
    outcome = forms.ChoiceField(
        label="Decision",
        choices=[(Outcome.APPROVED, "Approve"), (Outcome.DECLINED, "Decline")],
        widget=forms.RadioSelect,
    )
    reason = forms.CharField(
        label="Reason",
        help_text="The laboratory keeps your reason separate from the conversation.",
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class ExternalDecisionForm(ClientDecisionForm):
    reason = forms.CharField(
        label="Reason",
        help_text="Give the client's reason for this decision.",
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    received_from = forms.CharField(
        label="Received from", max_length=160, help_text="Who gave the decision for the client?"
    )
    received_via = forms.CharField(
        label="Received via",
        max_length=160,
        help_text="How did you receive it, for example by phone?",
    )


class ChangeRequestForm(RevisionForm):
    name = forms.CharField(label="Approval title", max_length=120)
    instructions = forms.CharField(
        label="What to approve",
        help_text="Describe the change and what it means for the client.",
        widget=forms.Textarea(attrs={"rows": 4}),
    )
