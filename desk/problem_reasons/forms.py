"""Setup forms and the staff ticket's single problem reason."""

from django import forms

from core.forms import REASON_HELP, SearchFilter, StyledForm
from desk.forms import ReasonForm, RevisionForm
from taxonomy.models import RequestCategory

from .models import CATEGORY_KEYS, ProblemReason
from .services import STALE_REASON, applied_version


class ReasonFilter(SearchFilter):
    category = forms.ModelChoiceField(
        label="Ticket category",
        queryset=RequestCategory.objects.filter(key__in=CATEGORY_KEYS),
        empty_label="All ticket categories",
        required=False,
    )
    status = forms.ChoiceField(
        choices=[("", "All statuses"), ("active", "Active"), ("retired", "Retired")],
        required=False,
    )


class ReasonNameForm(StyledForm, forms.Form):
    name = forms.CharField(
        max_length=ProblemReason._meta.get_field("name").max_length,
        help_text="Use a name staff can recognize. Leave out personal information.",
    )


class NewProblemReasonForm(ReasonNameForm):
    category = forms.ModelChoiceField(
        label="Ticket category",
        queryset=RequestCategory.objects.filter(
            key__in=CATEGORY_KEYS, parent__is_active=True, is_active=True
        ),
        empty_label="Choose a ticket category",
        help_text="The category stays the same once the problem reason is created.",
    )
    field_order = ["category", "name"]


class EditProblemReasonForm(ReasonNameForm, ReasonForm):
    field_order = ["name", "reason"]


class TicketReasonForm(RevisionForm):
    original_problem_reason = forms.CharField(
        widget=forms.HiddenInput, error_messages={"required": STALE_REASON}
    )
    problem_reason = forms.ChoiceField(error_messages={"invalid_choice": STALE_REASON})
    reason = forms.CharField(
        label="Correction reason",
        help_text="Required when replacing or clearing a saved problem reason. " + REASON_HELP,
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, data, *, ticket, expected_revision):
        self.options = {
            applied_version(reason): reason
            for reason in ProblemReason.objects.filter(category=ticket.category, retired_at=None)
        }
        current = applied_version(ticket.problem_reason)
        super().__init__(
            data,
            initial={
                "problem_reason": current if current == "none" or current in self.options else "",
                "original_problem_reason": current,
                "expected_revision": expected_revision,
            },
        )
        self.fields["problem_reason"].choices = [
            ("", "Choose a problem reason"),
            ("none", "No problem reason"),
            *((key, reason.name) for key, reason in self.options.items()),
        ]

    def clean_problem_reason(self):
        if hasattr(self.data, "getlist") and len(self.data.getlist("problem_reason")) != 1:
            raise forms.ValidationError(STALE_REASON)
        return self.options.get(self.cleaned_data["problem_reason"])
