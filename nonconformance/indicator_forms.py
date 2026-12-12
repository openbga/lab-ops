"""Inputs for the indicator register, monthly entries and review decisions."""

from django import forms

from core.change_reasons import reason_field
from core.forms import GroupedForm, SearchFilter, StyledForm
from core.lookups import RemoteSelect, staff_label
from desk.report_forms import ReportMonthForm

from . import indicators
from .forms import RevisionForm, TextAreaField
from .indicator_models import Direction, Measure
from .indicator_periods import this_month


class IndicatorFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False, choices=[("", "Active"), ("retired", "Retired"), ("any", "All")]
    )
    assignment = forms.ChoiceField(
        required=False, choices=[("", "Anyone"), ("mine", "Assigned to me")]
    )


class OwnerChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return staff_label(obj)


class ProblemChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.category.name} · {obj.name}"


class DetailsForm(StyledForm, forms.Form):
    kept_fetched = ("owner",)

    name = forms.CharField(max_length=160)
    definition = TextAreaField(
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Describe what counts and what to leave out.",
    )
    owner = OwnerChoice(
        queryset=None,
        empty_label="Choose an owner",
        widget=RemoteSelect("indicator-owners"),
        help_text="The person responsible for reviewing this indicator.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = indicators.owners()


class NewIndicatorForm(DetailsForm, GroupedForm):
    starts_on = forms.CharField(
        label="First month",
        strip=False,
        max_length=7,
        widget=forms.TextInput(attrs={"placeholder": "YYYY-MM", "autocomplete": "off"}),
        help_text="Use YYYY-MM. Choose the current month or an earlier month.",
    )
    review_months = forms.IntegerField(
        label="Review interval",
        min_value=1,
        max_value=12,
        widget=forms.NumberInput(attrs={"unit": "months"}),
        help_text="Review every 1 to 12 months, starting with the first month.",
    )
    measure = forms.ChoiceField(
        choices=[("", "Choose a measure"), *Measure.choices],
        help_text="Restricted tickets and pending service targets are excluded.",
    )
    problem_reason = ProblemChoice(
        queryset=None,
        required=False,
        empty_label="No problem reason",
        help_text="Choose a reason only for Tickets with a problem reason.",
    )
    unit = forms.CharField(
        required=False,
        max_length=40,
        help_text="Required only for Entered by hand. For example, checks.",
    )
    direction = forms.ChoiceField(choices=Direction.choices, widget=forms.RadioSelect)
    target = forms.DecimalField(
        max_digits=18,
        decimal_places=4,
        help_text="Monthly target. Use a whole number for counts and 0 to 100 for percentages.",
    )

    groups = (
        ("Indicator", (("name", "col-12"), ("definition", "col-12"), ("owner", "col-12"))),
        ("Review schedule", (("starts_on", "col-md-6"), ("review_months", "col-md-6"))),
        (
            "Monthly measure and target",
            (
                ("measure", "col-12"),
                ("problem_reason", "col-12"),
                ("unit", "col-12"),
                ("direction", "col-md-6"),
                ("target", "col-md-6"),
            ),
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["problem_reason"].queryset = indicators.problem_reasons()

    def clean_starts_on(self):
        month = ReportMonthForm({"month": self.cleaned_data["starts_on"]}, today=this_month())
        if not month.is_valid():
            raise forms.ValidationError(month.errors["month"])
        return month.cleaned_data["month"]


class EditIndicatorForm(DetailsForm, RevisionForm):
    reason = reason_field()


class RetireIndicatorForm(RevisionForm):
    reason = reason_field(help_text="Why is this indicator no longer needed?")


class EntryForm(RevisionForm):
    def __init__(self, *args, correcting, **kwargs):
        super().__init__(*args, **kwargs)
        if correcting:
            self.fields["reason"] = reason_field()


class ValueForm(EntryForm):
    value = forms.DecimalField(max_digits=18, decimal_places=4)
    note = TextAreaField(
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Explain where this figure came from.",
    )

    def __init__(self, *args, unit, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["value"].widget.attrs["unit"] = unit


class ReviewForm(EntryForm):
    action = TextAreaField(
        label="Action decided",
        max_length=4000,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Record the decision for this period. If no action is needed, say why.",
    )
