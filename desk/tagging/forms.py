"""Tag setup and the staff ticket editor."""

from django import forms
from django.db.models import Exists, OuterRef, Q

from core.forms import SearchFilter, StyledForm
from desk.forms import ReasonForm

from .models import TicketTag, TicketTagAssignment
from .services import STALE_TAGS, applied_versions


class TagFilter(SearchFilter):
    status = forms.ChoiceField(
        choices=[("", "All statuses"), ("active", "Active"), ("retired", "Retired")],
        required=False,
    )


class NewTagForm(StyledForm, forms.Form):
    name = forms.CharField(
        max_length=TicketTag._meta.get_field("name").max_length,
        help_text="All staff can see tag names. Leave out personal information.",
    )


class EditTagForm(NewTagForm, ReasonForm):
    field_order = ["name", "reason"]


class TicketTagsForm(ReasonForm):
    original_tags = forms.CharField(widget=forms.HiddenInput)
    field_order = ["tags", "reason"]
    tags = forms.MultipleChoiceField(
        required=False,
        help_text="Choose the tags to keep. You cannot add a retired tag back after removing it.",
        error_messages={"invalid_choice": STALE_TAGS},
    )

    def __init__(self, data, *, ticket, expected_revision):
        assigned = TicketTagAssignment.objects.filter(ticket=ticket, tag=OuterRef("pk"))
        choices = TicketTag.objects.annotate(applied=Exists(assigned)).filter(
            Q(retired_at=None) | Q(applied=True)
        )
        self.options = {f"{tag.pk}:{tag.revision}": tag for tag in choices}
        selected = [key for key, tag in self.options.items() if tag.applied]
        super().__init__(
            data,
            initial={
                "tags": selected,
                "expected_revision": expected_revision,
                "original_tags": applied_versions(self.options[key] for key in selected),
            },
        )
        self.fields["tags"].choices = [(key, str(tag)) for key, tag in self.options.items()]

    def clean_tags(self):
        return [self.options[key] for key in self.cleaned_data["tags"]]
