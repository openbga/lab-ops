"""The forms of the review records (audit_review.reviews): record and sign a review, add a note to
one, and set the review interval."""

from django import forms

from core.forms import StyledForm
from core.signing_forms import SigningForm

from . import reviews
from .models import EXAMINED, Outcome

DATE = {"type": "date"}


class ReviewForm(SigningForm):
    """Record and sign an audit review."""

    signing_kind = reviews.SIGNING_KIND
    password_help = "A signed review can be corrected by adding a note."
    password_required = "Enter your password to sign this review."

    period_from = forms.DateField(
        label="From",
        widget=forms.DateInput(attrs=DATE, format="%Y-%m-%d"),
        help_text="The first day of activity the review covers.",
    )
    period_to = forms.DateField(
        label="To",
        widget=forms.DateInput(attrs=DATE, format="%Y-%m-%d"),
        help_text=f"The last day it covers: today or earlier. A period covers at most "
        f"{reviews.MOST_DAYS} days, From and To included.",
    )
    examined = forms.MultipleChoiceField(
        label="Lists examined",
        required=False,
        choices=[(source.value, source.label) for source in EXAMINED],
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text="The lists of this workspace you went through for the period.",
    )
    examined_other = forms.CharField(
        label="Other records examined",
        required=False,
        max_length=reviews.OTHER_LIMIT,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="Records kept outside this application that you looked at too, such as the "
        "hosting provider's logs.",
    )
    outcome = forms.ChoiceField(
        label="Outcome",
        choices=Outcome.choices,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )
    findings = forms.CharField(
        label="Findings",
        required=False,
        max_length=reviews.TEXT_LIMIT,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="What you found and how you checked it. Required when there are findings "
        "that need follow-up.",
    )
    follow_up = forms.CharField(
        label="Follow-up",
        required=False,
        max_length=reviews.TEXT_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="What was done or is to be done, and by whom: a ticket or nonconformance "
        "number, for example.",
    )

    def clean(self):
        data = super().clean()
        for name, message in reviews.check_period(
            data.get("period_from"), data.get("period_to")
        ).items():
            if name not in self.errors:
                self.add_error(name, message)
        if not data.get("examined") and not (data.get("examined_other") or "").strip():
            self.add_error("examined", "Choose at least one list, or say what else was examined.")
        if data.get("outcome") == Outcome.FOLLOW_UP and not (data.get("findings") or "").strip():
            self.add_error("findings", "Say what was found that needs follow-up.")
        return data


class NoteForm(StyledForm, forms.Form):
    """Add a note to a signed review (reviews.add_note). `expected_revision` is the revision the
    review's page showed."""

    text = forms.CharField(
        label="Note",
        max_length=reviews.TEXT_LIMIT,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="A correction, or what the follow-up came to. It is added below the signed "
        "review and is not part of what was signed.",
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)


class IntervalForm(StyledForm, forms.Form):
    """Set how often reviews are due (reviews.set_interval), with a reason. `expected_revision` is
    the interval's revision the form showed."""

    interval_days = forms.IntegerField(
        label="Review every (days)",
        required=False,
        min_value=1,
        max_value=reviews.MOST_INTERVAL,
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
        help_text="The next review is due this many days after the last one was signed: 31 for "
        "about monthly, 92 for quarterly, 366 for yearly. Leave it empty for no interval.",
    )
    reason = forms.CharField(
        label="Reason",
        max_length=reviews.TEXT_LIMIT,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="Kept with the change and shown under Changes to the interval on this form.",
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
