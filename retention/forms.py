"""Filters and individual retention decisions."""

from django import forms

from core.forms import SearchFilter, StyledForm

from .models import MAX_PERIODS


class ReviewFilter(SearchFilter):
    category = forms.CharField(widget=forms.HiddenInput)
    source = forms.ChoiceField(label="Record type", required=False)
    mode = forms.ChoiceField(
        label="Show",
        required=False,
        choices=[("due", "Past period"), ("held", "On hold"), ("all", "All records")],
    )
    sort = forms.CharField(widget=forms.HiddenInput, required=False)
    per_page = forms.CharField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args, sources, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["source"].choices = [
            ("", "All types"),
            *((source.key, source.label) for source in sources),
        ]


class DecisionForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Kept in the history with your name. Leave out personal information.",
    )


class PeriodForm(DecisionForm):
    amount = forms.IntegerField(
        label="Amount",
        min_value=1,
        required=False,
        help_text="Leave blank to clear the period.",
    )
    unit = forms.ChoiceField(
        label="Unit",
        choices=[("", "Choose a unit"), *((unit, unit.capitalize()) for unit in MAX_PERIODS)],
        required=False,
    )

    def clean(self):
        data = super().clean()
        if "amount" in data and data["amount"] is None:
            data["unit"] = ""
        return data
