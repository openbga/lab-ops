"""Forms of the recurrence pages. They collect and shape input; who may record a decision and
whether it is still waiting are checked again in nonconformance.recurrence, whose refusals the
views show on these forms."""

from django import forms

from core.change_reasons import reason_field
from core.forms import SearchFilter

from .forms import RevisionForm
from .models import RecurrenceDecision

SHOW_WAITING, SHOW_MINE, SHOW_DECIDED, SHOW_ALL = "", "mine", "decided", "any"


class RecurrenceFilter(SearchFilter):
    show = forms.ChoiceField(
        required=False,
        label="Show",
        choices=[
            (SHOW_WAITING, "Waiting for a decision"),
            (SHOW_MINE, "Waiting on my CAPAs"),
            (SHOW_DECIDED, "Decided"),
            (SHOW_ALL, "All"),
        ],
    )
    decision = forms.ChoiceField(
        required=False, choices=[("", "Any decision"), *RecurrenceDecision.choices]
    )


class RecurrenceDecisionForm(RevisionForm):
    """Whether a possible recurrence is one, with a note. The revision is the mark's."""

    decision = forms.ChoiceField(
        label="Is it a recurrence?",
        choices=RecurrenceDecision.choices,
        widget=forms.RadioSelect,
    )
    note = reason_field(
        label="Note",
        max_length=2000,
        help_text="What you compared and why you decided. For example: the same labelling step "
        "failed again, so the corrective action did not hold; or: same area, but a different "
        "cause.",
    )
