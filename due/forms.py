"""Due list filters and the laboratory's reminder settings."""

from django import forms
from django.utils.translation import gettext_lazy as _

from core.forms import StyledForm


class WorkFilters(StyledForm, forms.Form):
    kind = forms.ChoiceField(label="Work type", required=False)
    overdue = forms.ChoiceField(
        label="Timing", choices=(("", "All dates"), ("1", _("Overdue only"))), required=False
    )

    def __init__(self, *args, sources, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kind"].choices = [
            ("", "All work types"),
            *((source.key, source.label) for source in sorted(sources, key=lambda s: s.label)),
        ]


class ViewState(forms.Form):
    """Carry the current view through the toolbar's GET form."""

    team = forms.CharField(widget=forms.HiddenInput)
    scope = forms.CharField(widget=forms.HiddenInput)
    sort = forms.CharField(widget=forms.HiddenInput)
    per_page = forms.CharField(widget=forms.HiddenInput)


class ReminderForm(StyledForm, forms.Form):
    ahead_days = forms.IntegerField(
        label="Remind before due",
        min_value=0,
        max_value=365,
        required=False,
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "unit": "days"}),
        help_text="Enter 0 to 365 days. Use 0 to start on the due date.",
    )
    repeat_days = forms.IntegerField(
        label="Repeat when overdue",
        min_value=1,
        max_value=365,
        required=False,
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "unit": "days"}),
        help_text="Enter 1 to 365 days between overdue reminders.",
    )
    reason = forms.CharField(
        label="Reason",
        max_length=4000,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="The audit history keeps your reason.",
    )
    expected_revision = forms.IntegerField(
        label="Settings revision", min_value=1, widget=forms.HiddenInput
    )

    def __init__(self, *args, current, **kwargs):
        super().__init__(
            *args,
            initial={
                "ahead_days": current.ahead_days,
                "repeat_days": current.repeat_days,
                "expected_revision": current.revision,
            },
            **kwargs,
        )
