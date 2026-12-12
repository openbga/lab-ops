"""Management meeting notes and the separately assigned follow-up."""

from django import forms

from core.change_reasons import reason_field
from core.forms import GroupedForm, SearchFilter, StaffChoiceField, StyledForm
from core.lookups import RemoteSelect
from nonconformance.forms import RevisionForm, TextAreaField

from . import selectors


class ActionFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False,
        choices=[
            ("", "All statuses"),
            ("open", "Open"),
            ("completed", "Completed"),
            ("withdrawn", "Withdrawn"),
        ],
    )


def _date(label):
    return forms.DateField(label=label, widget=forms.DateInput(attrs={"type": "date"}))


def _text(*, rows=3, max_length=2000, help_text=""):
    return TextAreaField(
        max_length=max_length,
        widget=forms.Textarea(attrs={"rows": rows}),
        help_text=help_text,
    )


class ReviewForm(GroupedForm, StyledForm, forms.Form):
    title = forms.CharField(max_length=160)
    held_on = _date("Held on")
    starts_on = _date("Period start")
    ends_on = _date("Period end")
    participants = _text(rows=2)
    minutes = _text(rows=6, max_length=12000)
    decisions = _text(rows=4, max_length=8000)

    groups = (
        (
            "Meeting",
            (
                ("title", "col-12"),
                ("held_on", "col-12"),
                ("starts_on", "col-md-6"),
                ("ends_on", "col-md-6"),
                ("participants", "col-12"),
            ),
        ),
        ("Record", (("minutes", "col-12"), ("decisions", "col-12"), ("reason", "col-12"))),
    )


class CorrectReviewForm(ReviewForm, RevisionForm):
    reason = reason_field()


class ActionForm(RevisionForm):
    kept_fetched = ("owner",)
    description = _text(
        help_text="Give the owner enough detail to act without reading the meeting minutes."
    )
    owner = StaffChoiceField(
        empty_label="Choose an owner", widget=RemoteSelect("management-action-owners")
    )
    due_on = _date("Due date")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = selectors.owners()


class EditActionForm(ActionForm):
    reason = reason_field()


class CompleteActionForm(RevisionForm):
    outcome = _text(rows=4, help_text="Describe what was done.")


class CorrectOutcomeForm(CompleteActionForm):
    reason = reason_field()


class WithdrawActionForm(RevisionForm):
    reason = reason_field(help_text="Explain why this action is no longer needed.")
