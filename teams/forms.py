from django import forms
from django.db.models import Q

from accounts.confirmation import ConfirmIdentity
from core.forms import REASON_HELP, ActiveFilter, GroupedForm, StaffChoiceField, StyledForm
from core.lab_profile_forms import GroupedForm as PolicyGroupedForm
from locations.models import PerformingLaboratory, locations_enabled

from .access import MAX_REASON
from .models import Team


class TeamForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        ("Team", (("name", "col-md-6"), ("laboratory", "col-md-6"), ("description", "col-12"))),
        ("Routing", (("is_default", "col-12"), ("is_active", "col-12"))),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = Team
        fields = ["name", "laboratory", "description", "is_default"]
        widgets = {"description": forms.Textarea(attrs={"rows": 2})}
        labels = {"is_default": "Default team"}
        help_texts = {
            "is_default": "Receives tickets whose category names no team. Choosing it moves "
            "the default here."
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not locations_enabled():
            self.fields.pop("laboratory")
            return
        field = self.fields["laboratory"]
        choices = Q(is_active=True)
        if self.instance.pk:
            choices |= Q(pk=self.instance.laboratory_id)
            field.help_text = (
                "Move or finish outstanding tickets first. Closed tickets keep their laboratory. "
                "With region access on, moving the team also changes what its members can read."
            )
        else:
            self.initial["laboratory"] = None
            field.empty_label = "Choose a laboratory"
        field.queryset = PerformingLaboratory.objects.filter(choices)

    def _get_validation_exclusions(self):
        """Every model rule except "one default team": choosing the default moves it here
        (teams.services), so another default team is not an error."""
        return super()._get_validation_exclusions() | {"is_default"}


class TeamEditForm(TeamForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for change", help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2})
    )

    class Meta(TeamForm.Meta):
        fields = [*TeamForm.Meta.fields, "is_active"]
        labels = {**TeamForm.Meta.labels, "is_active": "Active"}
        help_texts = {
            "is_active": "Clear to stop routing new tickets here. Its tickets and history stay."
        }


class MemberForm(StyledForm, forms.Form):
    user = StaffChoiceField(label="Person", empty_label="Choose a person")
    is_lead = forms.BooleanField(required=False, label="Team lead")


class TeamFilter(ActiveFilter):
    staffing = forms.ChoiceField(
        label="Staffing",
        required=False,
        choices=[("", "Any staffing"), ("no-active-member", "No active staff member")],
    )


class TeamPolicyForm(ConfirmIdentity, PolicyGroupedForm, StyledForm, forms.Form):
    is_enabled = forms.TypedChoiceField(
        label="Limit staff access by team",
        choices=(("off", "Off"), ("on", "On")),
        coerce=lambda value: value == "on",
        help_text="When on, staff usually need to belong to the ticket’s team. "
        "Check who needs a team before you turn it on. Region and performing laboratory limits "
        "still apply.",
    )
    reason = forms.CharField(
        label="Reason",
        max_length=MAX_REASON,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    groups = (("Staff access", ["is_enabled", "reason"]),)
