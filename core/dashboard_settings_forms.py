"""The Dashboard settings form (core.dashboard_settings_views). The service
(core.dashboard_settings.save_settings) checks the range, the role and the revision again; the
form reads the typed values."""

from django import forms

from core.forms import StyledForm

from .dashboard_settings import (
    COMPLAINT_DAYS_MAX,
    COMPLAINT_DAYS_MIN,
    WAITING_DAYS_MAX,
    WAITING_DAYS_MIN,
)

COMPLAINT_RANGE = f"Choose from {COMPLAINT_DAYS_MIN} to {COMPLAINT_DAYS_MAX} days."
OUT_OF_RANGE = f"Choose from {WAITING_DAYS_MIN} to {WAITING_DAYS_MAX} days."


class DashboardSettingsForm(StyledForm, forms.Form):
    waiting_on_client_days = forms.IntegerField(
        label="Waiting on the client too long after (days)",
        min_value=WAITING_DAYS_MIN,
        max_value=WAITING_DAYS_MAX,
        error_messages={
            "min_value": OUT_OF_RANGE,
            "max_value": OUT_OF_RANGE,
            "invalid": "Enter a whole number of days.",
        },
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
        help_text=(
            "On My work, a ticket assigned to someone counts as waiting on the client too long "
            "when it has waited on the client for more than this many whole days since the latest "
            f"change to that status. From {WAITING_DAYS_MIN} to {WAITING_DAYS_MAX}; 7 until it "
            "is changed."
        ),
    )
    complaint_days = forms.IntegerField(
        label="Complaint without a decision after (days)",
        min_value=COMPLAINT_DAYS_MIN,
        max_value=COMPLAINT_DAYS_MAX,
        error_messages={
            "min_value": COMPLAINT_RANGE,
            "max_value": COMPLAINT_RANGE,
            "invalid": "Enter a whole number of days.",
        },
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
        help_text=(
            "Desk oversight flags complaints still awaiting a decision more than this many "
            "whole laboratory days after logging. Choose from 1 to 60 days. The initial value is 5."
        ),
    )
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="Kept with the change and shown under Changes to the settings on this form.",
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
