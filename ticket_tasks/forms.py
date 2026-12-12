"""Use the desk's combined team and member choice, even for cross-team work."""

from django import forms

from core.forms import REASON_HELP, SearchFilter
from desk.forms import RevisionForm, assign_choices, parse_assignment
from locations.models import locations_enabled

from .models import Outcome
from .selectors import task_recipients


class TaskFilter(SearchFilter):
    overdue = forms.ChoiceField(
        label="Due", required=False, choices=[("", "All dates"), ("1", "Overdue")]
    )


class AssignmentForm(RevisionForm):
    title = forms.CharField(max_length=120)
    assign_to = forms.ChoiceField(label="Assign to")
    note = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="For staff only. Keep sensitive details out of tasks.",
    )

    def arguments(self):
        values = self.cleaned_data.copy()
        destination = values.pop("assign_to")
        team, assignee = (None, None) if destination == "ticket" else parse_assignment(destination)
        return dict(values, team=team, assignee=assignee)


class AddForm(AssignmentForm):
    due_date = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text="The ticket laboratory's date.",
    )

    def __init__(self, *args, ticket, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assign_to"].choices = assign_choices(
            "Choose a team or person",
            locations=locations_enabled(),
            same_team=ticket.category.is_restricted,
            ticket=ticket if ticket.category.is_restricted else None,
            eligible_users=task_recipients(ticket),
        )
        if ticket.category.is_restricted:
            self.fields["assign_to"].help_text = "Only the ticket team can receive restricted work."


class FinishForm(RevisionForm):
    outcome = forms.ChoiceField(choices=[("", "Choose an outcome"), *Outcome.choices])
    result = forms.CharField(
        label="Work done or reason for cancelling",
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Staff can see this permanent record.",
    )


class RecipeForm(AssignmentForm):
    key = forms.SlugField(max_length=60, help_text="A permanent code for this task on this form.")
    after_approval = forms.BooleanField(
        required=False,
        label="Wait for final approval",
        help_text="Without a final approval, this task will never start.",
    )
    active = forms.BooleanField(
        required=False, initial=True, help_text="Use this task on future tickets."
    )
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 2}), help_text=REASON_HELP)
    field_order = ["key", "title", "assign_to", "note", "after_approval", "active", "reason"]

    def __init__(self, *args, template, recipe=None, **kwargs):
        initial = {"expected_revision": template.revision, "assign_to": "ticket"}
        if recipe:
            for name in ("title", "note", "after_approval", "active"):
                initial[name] = getattr(recipe, name)
            if recipe.team_id:
                initial["assign_to"] = f"{recipe.team_id}:{recipe.assignee_id or ''}"
        super().__init__(*args, initial=initial, **kwargs)
        del self.fields["key" if recipe else "reason"]
        choices = [("ticket", "Ticket team when the task starts")]
        if not template.category.is_restricted:
            choices.extend(assign_choices(locations=locations_enabled()))
        field = self.fields["assign_to"]
        field.choices = choices
        if not field.valid_value(initial["assign_to"]):
            field.choices = [("", "Choose a new destination"), *choices]
            field.help_text = "The previous assignment is unavailable. Choose a new destination."
        elif template.category.is_restricted:
            field.help_text = "Restricted forms use the ticket team."
