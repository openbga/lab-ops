"""Approval work filters and forms."""

from django import forms

from core.forms import SearchFilter
from desk.forms import RevisionForm
from teams.models import Team

from .runtime_models import HUMAN, Outcome


class WorkFilter(SearchFilter):
    team = forms.ModelChoiceField(
        label="Team", queryset=Team.objects.none(), required=False, empty_label="My decisions"
    )
    overdue = forms.ChoiceField(
        label="Due", required=False, choices=[("", "Any time"), ("1", "Overdue")]
    )

    def __init__(self, *args, teams, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["team"].queryset = teams


class DecisionForm(RevisionForm):
    outcome = forms.ChoiceField(
        label="Decision",
        choices=[(choice, choice.label) for choice in HUMAN],
        widget=forms.RadioSelect,
    )
    reason = forms.CharField(
        label="Reason",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Staff only. Required if you approve with changes or decline.",
    )
    reply = forms.CharField(
        label="Reply to client",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="This appears in the ticket conversation and can be read in the client portal.",
    )

    def clean(self):
        data = super().clean()
        if data.get("outcome") in (Outcome.CHANGES, Outcome.DECLINED) and not data.get("reason"):
            self.add_error("reason", "Enter a reason for this decision.")
        return data
