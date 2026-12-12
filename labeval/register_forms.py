"""Staff input for the software register."""

from django import forms

from core.change_reasons import reason_field
from core.forms import GroupedForm, SearchFilter, StaffChoiceField, StyledForm
from core.lookups import RemoteSelect, role_holders

from .models import RiskLevel


class SystemFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False,
        label="Status",
        choices=[
            ("", "All systems"),
            ("active", "Active systems"),
            ("approved", "Approved for use"),
            ("validating", "Under validation"),
            ("retired", "Retired systems"),
            ("withdrawn", "Has a withdrawn version"),
        ],
    )
    mine = forms.ChoiceField(
        required=False, label="Owner", choices=[("", "Any owner"), ("yes", "Owned by me")]
    )
    risk_level = forms.ModelChoiceField(
        required=False, queryset=RiskLevel.objects.all(), empty_label="Any risk level"
    )


class NoteField(forms.CharField):
    def __init__(self, **kwargs):
        super().__init__(max_length=2000, widget=forms.Textarea(attrs={"rows": 2}), **kwargs)

    def to_python(self, value):
        value = super().to_python(value)
        return value.replace("\r\n", "\n").replace("\r", "\n") if value else value


def owner_field():
    return StaffChoiceField(
        queryset=role_holders(), widget=RemoteSelect("role-holders"), empty_label="Choose an owner"
    )


class VersionForm(StyledForm, GroupedForm, forms.Form):
    label = forms.CharField(
        label="Version",
        max_length=100,
        help_text="Use the supplier’s label or your own revision number.",
    )
    supplier = forms.CharField(
        max_length=200, help_text="For software you wrote, name your laboratory or team."
    )
    intended_use = NoteField(
        help_text="What will staff use this version for? Include the decisions it supports."
    )
    configuration = NoteField(
        help_text="Describe the settings and features you will use. Leave out passwords and keys."
    )
    connections = NoteField(
        label="Connected systems",
        required=False,
        help_text="Name the systems and describe the data they exchange.",
    )
    risk_level = forms.ModelChoiceField(
        queryset=RiskLevel.objects.filter(is_active=True), empty_label="Choose a risk level"
    )
    risk_reason = NoteField(
        label="Reason for risk level",
        help_text="What could go wrong and how would that affect the work?",
    )
    groups = (
        ("System", (("name", "col-md-6"), ("owner", "col-md-6"))),
        (
            "Version and use",
            (
                ("label", "col-md-6"),
                ("supplier", "col-md-6"),
                ("changes", "col-12"),
                ("intended_use", "col-12"),
                ("configuration", "col-12"),
                ("connections", "col-12"),
            ),
        ),
        ("Risk", (("risk_level", "col-12"), ("risk_reason", "col-12"))),
    )


class SystemForm(VersionForm):
    name = forms.CharField(
        label="System name", max_length=200, help_text="Choose a permanent name for the register."
    )
    owner = owner_field()


class AddVersionForm(VersionForm):
    changes = NoteField(
        label="What changed",
        help_text="Explain what changed and why this version needs evaluation.",
    )
    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


def version_initial(version):
    if version is None:
        return {}
    return {
        field: getattr(version, field)
        for field in VersionForm.base_fields
        if field != "risk_level" or version.risk_level.is_active
    }


class OwnerForm(StyledForm, forms.Form):
    owner = owner_field()
    reason = reason_field(help_text="Explain why this person is taking over.")
    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class WithdrawForm(StyledForm, forms.Form):
    reason = reason_field(
        help_text="The proposal stays on file. Why are you stopping work on this version?"
    )
    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class RiskForm(StyledForm, forms.Form):
    name = forms.CharField(max_length=80, help_text="Give this level a unique, permanent name.")
    rank = forms.IntegerField(
        min_value=1,
        max_value=32767,
        widget=forms.TextInput(attrs={"inputmode": "numeric"}),
        help_text="Enter a whole number from 1 to 32767. Lower numbers appear first.",
    )
    description = NoteField(required=False, help_text="When should staff use this level?")


class RetireRiskForm(StyledForm, forms.Form):
    reason = reason_field(
        help_text="Existing records keep this level. Explain why staff should stop choosing it."
    )
