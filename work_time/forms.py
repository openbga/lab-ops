"""Staff time fields shared by the ticket composer and the record and correction dialogs."""

from django import forms
from django.db.models import Q
from django.utils import timezone

from core.forms import REASON_HELP, StyledForm
from taxonomy.models import RequestCategory

from .models import DAY_MINUTES, TimePolicy


def duration_field(*, correction=False):
    return forms.IntegerField(
        label="Duration",
        min_value=0 if correction else 1,
        max_value=DAY_MINUTES,
        widget=forms.NumberInput(attrs={"unit": "min"}),
        help_text=(
            "Enter 0 to cancel this time entry."
            if correction
            else "Enter whole minutes, up to 1,440."
        ),
    )


class WorkDateInput(forms.DateInput):
    """The shared calendar's Today and Yesterday use the ticket's laboratory day."""

    zone = None

    def render(self, *args, **kwargs):
        with timezone.override(self.zone):
            return super().render(*args, **kwargs)


class TimeFields(forms.Form):
    minutes = duration_field()
    worked_on = forms.DateField(
        label="Worked on",
        widget=WorkDateInput(attrs={"type": "date"}),
    )
    work_note = forms.CharField(
        label="Work note", required=False, widget=forms.Textarea(attrs={"rows": 2})
    )


class RecordTimeForm(StyledForm, TimeFields):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)


class CorrectTimeForm(RecordTimeForm):
    minutes = duration_field(correction=True)
    reason = forms.CharField(help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2}))


class CategoriesField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        suffix = "" if obj.is_active and obj.parent.is_active else " (inactive)"
        return f"{obj.parent.name} › {obj.name}{suffix}"


class TimePolicyForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    mode = forms.ChoiceField(
        label="Require time before resolution",
        choices=TimePolicy.Mode.choices,
        widget=forms.RadioSelect,
        help_text="Staff must record at least one minute to resolve a ticket under this rule.",
    )
    categories = CategoriesField(
        queryset=RequestCategory.objects.none(),
        required=False,
        help_text="Choose one or more for Selected categories. Other options clear the selection.",
    )
    reason = forms.CharField(help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, current, **kwargs):
        selected = [item.pk for item in current.categories.all()]
        super().__init__(
            *args,
            initial={
                "expected_revision": current.revision,
                "mode": current.mode,
                "categories": selected,
            },
            **kwargs,
        )
        self.fields["categories"].queryset = (
            RequestCategory.objects.filter(
                Q(is_active=True, parent__is_active=True) | Q(pk__in=selected),
                parent__isnull=False,
            )
            .select_related("parent")
            .order_by("parent__name", "name", "pk")
        )
