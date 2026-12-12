"""Setup fields and filters for reusable replies and internal notes."""

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q

from core.forms import REASON_HELP, SearchFilter, StyledForm
from teams.models import Team

from .models import KIND_CHOICES, PLACEHOLDERS, ReplyTemplate, validate_text


class ReplyTemplateFilter(SearchFilter):
    status = forms.ChoiceField(
        label="Status",
        choices=[("", "All statuses"), ("active", "Active"), ("retired", "Retired")],
        required=False,
    )
    kind = forms.ChoiceField(
        label="Use for", choices=[("", "Replies and notes"), *KIND_CHOICES], required=False
    )


class TeamField(forms.ModelChoiceField):
    def label_from_instance(self, team):
        return team.name if team.is_active else f"{team.name} (inactive)"

    def clean(self, value):
        team = super().clean(value)
        if team is not None and not team.is_active:
            raise ValidationError("Choose an active team or All staff.")
        return team


def reason_field():
    return forms.CharField(
        label="Reason", help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2})
    )


class RetireTemplateForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = reason_field()


class ReplyTemplateForm(StyledForm, forms.Form):
    name = forms.CharField(
        label="Name", max_length=ReplyTemplate._meta.get_field("name").max_length
    )
    kind = forms.ChoiceField(label="Use for", choices=KIND_CHOICES, initial="reply")
    team = TeamField(
        label="Team",
        queryset=Team.objects.none(),
        empty_label="All staff",
        required=False,
        help_text="Choose a team to offer the template only to its members.",
    )
    text = forms.CharField(
        label="Template text",
        max_length=ReplyTemplate._meta.get_field("text").max_length,
        validators=[validate_text],
        widget=forms.Textarea(attrs={"rows": 6}),
        help_text=(
            "Use plain text. To insert the ticket number, client name or laboratory name, "
            f"type {', '.join(PLACEHOLDERS)}."
        ),
    )
    reason = reason_field()
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)

    def __init__(self, data, *, entry):
        initial = (
            {
                "name": entry.name,
                "kind": entry.kind,
                "team": entry.team_id,
                "text": entry.text,
                "expected_revision": entry.revision,
            }
            if entry
            else {}
        )
        super().__init__(data, initial=initial)
        teams = Q(is_active=True)
        if entry and entry.team_id:
            teams |= Q(pk=entry.team_id)
        self.fields["team"].queryset = Team.objects.filter(teams)
        if entry is None:
            del self.fields["reason"], self.fields["expected_revision"]

    def preview(self):
        """A preview reads the form without requiring a reason to save."""
        reason = self.fields.get("reason")
        if reason:
            reason.required = False
        valid = self.is_valid()
        if reason:
            reason.required = True
        return valid
