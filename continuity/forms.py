"""Filters and entry forms for the two continuity registers."""

import re

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from client_notices.models import Notice
from core.change_reasons import reason_field
from core.forms import GroupedForm, SearchFilter, StyledForm
from core.lookups import Lookup, RemoteSelect, register
from due.common import register_number
from nonconformance.forms import RevisionForm, TextAreaField

from . import selectors
from .models import Kind


def _notice_label(notice):
    return f"{notice.number} · {notice.title}"


def _notice_options(request):
    selectors.require_manager(request.user)
    return selectors.notices(request.user).alias(search_number=register_number("CN-", "pk"))


register(
    Lookup(
        "continuity-notices",
        _notice_options,
        ("search_number", "title"),
        ("title", "pk"),
        label=_notice_label,
    )
)


class NoticeChoice(forms.ModelChoiceField):
    def __init__(self, *, label="Client notice", **kwargs):
        super().__init__(
            label=label,
            required=False,
            queryset=Notice.objects.none(),
            widget=RemoteSelect("continuity-notices"),
            **kwargs,
        )

    def label_from_instance(self, obj):
        return _notice_label(obj)


class DisruptionFilter(SearchFilter):
    state = forms.ChoiceField(
        label="Status",
        required=False,
        choices=[("", "All statuses"), ("ongoing", "Ongoing"), ("restored", "Restored")],
    )
    kind = forms.ChoiceField(
        label="Service", required=False, choices=[("", "All services"), *Kind.choices]
    )
    notice = NoticeChoice(empty_label="All notices")

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["notice"].queryset = selectors.notices(actor)


class LaboratoryTime(forms.DateTimeField):
    """Require a local clock time. Django also accepts dates alone and explicit offsets."""

    def __init__(self, **kwargs):
        super().__init__(
            widget=forms.DateTimeInput(
                attrs={"type": "datetime-local", "step": "any"}, format="%Y-%m-%dT%H:%M"
            ),
            **kwargs,
        )

    def to_python(self, value):
        if (
            value
            and isinstance(value, str)
            and not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}(:[0-9]{2})?", value
            )
        ):
            raise ValidationError("Enter a date and time as YYYY-MM-DD HH:MM.")
        with timezone.override(None):
            return super().to_python(value)


class DisruptionForm(GroupedForm, StyledForm, forms.Form):
    kept_fetched = ("notice",)
    title = forms.CharField(max_length=160)
    kind = forms.ChoiceField(
        label="Service", choices=[("", "Choose a service status"), *Kind.choices]
    )
    started_at = LaboratoryTime(label="Started at")
    ended_at = LaboratoryTime(
        label="Ended at", required=False, help_text="Leave blank while the disruption is ongoing."
    )
    affected = TextAreaField(
        label="What was affected", max_length=2000, widget=forms.Textarea(attrs={"rows": 3})
    )
    actions = TextAreaField(
        label="Actions taken", max_length=2000, widget=forms.Textarea(attrs={"rows": 3})
    )
    notice = NoticeChoice(
        label="Client notice (optional)",
        empty_label="No linked notice",
        help_text="Search by number or title. Linking a notice sends nothing to clients.",
    )

    groups = (
        (
            "Disruption details",
            (
                ("title", "col-12"),
                ("kind", "col-12"),
                ("started_at", "col-md-6"),
                ("ended_at", "col-md-6"),
            ),
        ),
        (
            "Impact and response",
            (("affected", "col-12"), ("actions", "col-12"), ("notice", "col-12")),
        ),
        ("Change", (("reason", "col-12"),)),
    )

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["notice"].queryset = selectors.notices(actor)
        for name in ("started_at", "ended_at"):
            widget = self.fields[name].widget
            if self.is_bound and (typed := self[name].value()):
                # The native input empties invalid times before the text editor can read them.
                widget.attrs["data-vr-date-text"] = typed
            if (moment := self.initial.get(name)) and moment.second:
                widget.format = "%Y-%m-%dT%H:%M:%S"


class EditDisruptionForm(DisruptionForm, RevisionForm):
    reason = reason_field(label="Reason for change")

    def clean(self):
        data = super().clean()
        # The picker displays at most seconds. An unrelated edit must keep the original instant.
        for name in ("started_at", "ended_at"):
            original = self.initial.get(name)
            if original and data.get(name) == original.replace(microsecond=0):
                data[name] = original
        return data


class ExerciseForm(GroupedForm, StyledForm, forms.Form):
    occurred_on = forms.DateField(
        label="Exercise date", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
    )
    scenario = TextAreaField(max_length=1000, widget=forms.Textarea(attrs={"rows": 3}))
    lessons = TextAreaField(
        label="Lessons learned", max_length=2000, widget=forms.Textarea(attrs={"rows": 4})
    )
    groups = (
        (
            "Exercise details",
            (("occurred_on", "col-md-6"), ("scenario", "col-12"), ("lessons", "col-12")),
        ),
        ("Change", (("reason", "col-12"),)),
    )


class CorrectExerciseForm(ExerciseForm, RevisionForm):
    reason = reason_field(label="Reason for change")
