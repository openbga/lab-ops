from django import forms
from django.conf import settings

from accounts.confirmation import ConfirmIdentity
from core.forms import REASON_HELP, StyledForm
from core.lab_profile_forms import GroupedForm
from core.lookups import RemoteSelect, role_holders, staff_label
from locations.models import Region

from .services import MAX_REASON


class AccessForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=MAX_REASON,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class PolicyForm(AccessForm):
    is_enabled = forms.TypedChoiceField(
        label="Limit staff access by region and performing laboratory",
        choices=(("off", "Off"), ("on", "On")),
        coerce=lambda value: value == "on",
        help_text="When on, staff need a grant for the ticket’s region or a team in its "
        "performing laboratory. Other restrictions still apply.",
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    groups = (("Staff access", ["is_enabled", "reason"]),)


class LastDayForm(AccessForm):
    last_day = forms.DateField(
        required=False,
        label="Last day",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text=f"Optional. Access ends after this day in {settings.TIME_ZONE}. "
        "Leave empty for no end.",
    )


class AddGrantForm(LastDayForm):
    user = forms.ModelChoiceField(
        label="Staff account",
        empty_label="Choose an account",
        queryset=role_holders(),
        widget=RemoteSelect("role-holders"),
    )
    region = forms.TypedChoiceField(
        label="Region",
        coerce=lambda value: None if value == "every" else int(value),
        help_text="Add named regions one at a time. Every region also covers tickets without "
        "a region and cannot be combined with named regions.",
    )
    groups = (("Region grant", ["user", "region", "last_day", "reason"]),)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].label_from_instance = staff_label
        # A blank or missing choice must never confer the broadest access.
        self.fields["region"].choices = [
            ("", "Choose a region"),
            ("every", "Every region"),
            *(
                (str(row.pk), f"Region · {row.name}")
                for row in Region.objects.filter(is_active=True)
            ),
        ]


class EditGrantForm(LastDayForm):
    shown_day = forms.DateField(widget=forms.HiddenInput, required=False)
    original_state = forms.CharField(widget=forms.HiddenInput)
    groups = (("Grant duration", ["last_day", "reason"]),)


class RemoveGrantForm(AccessForm):
    original_state = forms.CharField(widget=forms.HiddenInput)
    groups = (("Remove grant", ["reason"]),)
