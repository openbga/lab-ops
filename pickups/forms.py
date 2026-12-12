"""Standing pickup setup uses local dates and wall times in the selected zone."""

from calendar import day_name

from django import forms
from django.conf import settings

from core.forms import REASON_HELP, GroupedForm, StyledForm
from locations.timezones import zone_choices

from . import services


def _time(label):
    return forms.TimeField(
        label=label,
        input_formats=("%H:%M", "%I:%M %p", "%I:%M%p"),
        widget=forms.TimeInput(format="%H:%M", attrs={"placeholder": "HH:MM"}),
        help_text="For example, 14:30 or 2:30 pm.",
    )


def _reason():
    return forms.CharField(
        max_length=2000, widget=forms.Textarea(attrs={"rows": 3}), help_text=REASON_HELP
    )


class StopForm(StyledForm, forms.Form):
    reason = _reason()


class ScheduleForm(GroupedForm, StyledForm, forms.Form):
    category = forms.TypedChoiceField(
        label="Ticket category",
        coerce=int,
        help_text="Each date opens an internal ticket without a ticket form.",
    )
    time_zone = forms.ChoiceField(choices=zone_choices, help_text="Use the site's local time.")
    weekdays = forms.TypedMultipleChoiceField(
        choices=enumerate(day_name),
        coerce=int,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text="Choose one or more days each week.",
    )
    first_on = forms.DateField(
        label="First date",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="Start today or later, on or before the first pickup.",
    )
    last_on = forms.DateField(
        label="Last date",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="Includes this date. Leave blank to continue until stopped.",
    )
    starts_at = _time("Window start")
    ends_at = _time("Window end")
    reason = _reason()

    groups = (
        ("Ticket", (("category", "col-12"),)),
        (
            "Schedule",
            (
                ("time_zone", "col-12"),
                ("weekdays", "col-12"),
                ("first_on", "col-12 col-md-6"),
                ("last_on", "col-12 col-md-6"),
                ("starts_at", "col-12 col-md-6"),
                ("ends_at", "col-12 col-md-6"),
            ),
        ),
        ("History", (("reason", "col-12"),)),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["time_zone"].initial = settings.TIME_ZONE
        groups = {}
        for category in services.eligible_categories().select_related("parent"):
            groups.setdefault(category.parent.name, []).append((category.pk, category.name))
        self.no_categories = not groups
        self.fields["category"].choices = [("", "Choose a category"), *groups.items()]
