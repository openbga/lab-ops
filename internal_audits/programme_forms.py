"""Forms of the audit programme pages. They collect and shape input; every rule on a change (who
may make it, required values, the period, an item's frequency, the programme's state) is checked
again in internal_audits.programme_services, whose refusals the views show on these forms."""

from django import forms

from core.forms import REASON_HELP, SearchFilter, StyledForm
from nonconformance.forms import RevisionForm

from .forms import _text
from .models import AUDITS_DUE_LIMIT, Factor, ProgrammeStatus

SHOW_CURRENT, SHOW_ALL = "", "any"


class ProgrammeFilter(SearchFilter):
    show = forms.ChoiceField(
        required=False,
        label="Show",
        choices=[(SHOW_CURRENT, "Current and future"), (SHOW_ALL, "All")],
    )
    status = forms.ChoiceField(
        required=False, choices=[("", "Any status"), *ProgrammeStatus.choices]
    )


class ProgrammeFields(StyledForm, forms.Form):
    title = forms.CharField(
        max_length=160, help_text="Such as Internal audit programme 2027, or the site it covers."
    )
    period_from = forms.DateField(
        label="Period from", widget=forms.DateInput(attrs={"type": "date"})
    )
    period_to = forms.DateField(
        label="Period to",
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text="At most three years. The laboratory sets its own cycle.",
    )
    approach = _text(
        "Methods, responsibilities and reporting",
        rows=5,
        max_length=4000,
        help_text="How audits are carried out, who plans and conducts them, and how and to whom "
        "results are reported.",
    )

    def clean(self):
        data = super().clean()
        start, end = data.get("period_from"), data.get("period_to")
        if start and end and end < start:
            self.add_error("period_to", "Choose the first day or a later one.")
        return data


class ProgrammeCreateForm(ProgrammeFields):
    pass


class ProgrammeEditForm(ProgrammeFields, RevisionForm):
    reason = _text(
        "Reason",
        rows=2,
        required=False,
        help_text="Why the programme changes. Needed once it has been approved; kept with the "
        "change in the history.",
    )

    def __init__(self, *args, approved=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reason"].required = approved
        self.fields["reason"].label = "Reason" if approved else "Reason (optional)"


# No default: the laboratory chooses each item's frequency (an empty first choice, so a form saved
# without choosing one is refused).
AUDITS_DUE_CHOICES = [
    ("", "Choose how many"),
    (1, "1: once in the period"),
    *((count, f"{count}: one in each of {count} equal parts") for count in range(2, 13)),
]
assert len(AUDITS_DUE_CHOICES) == AUDITS_DUE_LIMIT + 1


class ItemForm(RevisionForm):
    area = forms.CharField(
        max_length=80,
        help_text="The section, site or activity, in the laboratory's own terms.",
    )
    processes = _text(
        "Processes",
        rows=2,
        required=False,
        max_length=1000,
        help_text="Such as specimen reception, reporting, or complaint handling.",
    )
    requirements = _text(
        "Requirements and documents",
        rows=2,
        required=False,
        max_length=2000,
        help_text="The clauses of a standard, rules, and the laboratory's procedures by number.",
    )
    audits_due = forms.TypedChoiceField(
        label="Audits in the period",
        coerce=int,
        empty_value=None,
        choices=AUDITS_DUE_CHOICES,
        help_text="The period is split into this many equal parts, one audit due in each.",
    )
    factors = forms.MultipleChoiceField(
        label="What the frequency takes into account",
        required=False,
        choices=Factor.choices,
        widget=forms.CheckboxSelectMultiple,
    )
    reason = _text(
        "Reason for the frequency",
        rows=3,
        max_length=1000,
        help_text="Why this area is audited this often: its importance, changes, earlier results, "
        "nonconformances or complaints.",
    )

    def __init__(self, *args, approved=None, **kwargs):
        """`approved`: editing an item an approval has included (True) or not (False); None when
        adding one, which has no reason for the change."""
        super().__init__(*args, **kwargs)
        if approved is not None:
            self.fields["change_reason"] = _text(
                "Reason for the change" if approved else "Reason for the change (optional)",
                rows=2,
                required=approved,
                help_text=REASON_HELP,
            )
