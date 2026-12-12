"""Browser forms for the ticket email channel and held email decisions."""

from django import forms

from core.change_reasons import reason_field
from taxonomy.models import RequestCategory

from . import policy
from .intake import HOLD_REASONS
from .models import Mailbox


def category_label(category):
    return f"{category.parent.name} / {category.name}" if category.parent_id else category.name


class MailboxForm(forms.Form):
    enabled = forms.BooleanField(label="Enable ticket email", required=False)
    category = forms.ModelChoiceField(
        label="New ticket category",
        queryset=RequestCategory.objects.none(),
        required=False,
        empty_label="Choose a category",
        help_text="Required when ticket email is enabled. New email tickets use this category.",
    )
    text_categories = forms.ModelMultipleChoiceField(
        label="Categories that can email reply text",
        queryset=RequestCategory.objects.none(),
        required=False,
        help_text=(
            "Leave empty to email only portal links. "
            "With a category selected, eligible replies can include their text."
        ),
    )
    reason = reason_field(help_text="Explain the change. Leave out personal information.")
    expected_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    expected_route = forms.ChoiceField(widget=forms.HiddenInput)

    def __init__(self, *args, available, route_stamp, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["expected_route"].choices = [(route_stamp, route_stamp)]
        self.initial["expected_route"] = route_stamp
        for name in ("category", "text_categories"):
            choices = policy.eligible_categories(intake=name == "category")
            if self.is_bound and not self["enabled"].value():
                # Accept previously saved choices on a disable request. Policy rechecks
                # them under lock and clears any that are no longer eligible.
                saved = Mailbox.objects.filter(enabled=True).values(name)
                choices |= RequestCategory.objects.filter(pk__in=saved)
            self.fields[name].queryset = choices.select_related("parent")
            self.fields[name].label_from_instance = category_label
        if not available:
            self.fields[
                "enabled"
            ].help_text = "The deployment must be ready before you can enable email."


class HeldFilter(forms.Form):
    reason = forms.ChoiceField(
        label="Reason held", required=False, choices=[("", "All reasons"), *HOLD_REASONS.items()]
    )


class ReleaseHeldForm(forms.Form):
    verified = forms.BooleanField(
        label="I independently verified the sender and message",
        help_text="Use a trusted contact method already on record for the client organization.",
    )
    reason = reason_field(
        help_text="Record how you verified the message. Leave out personal information."
    )


class DismissHeldForm(forms.Form):
    reason = reason_field(
        help_text="Explain why you are dismissing it. Leave out personal information."
    )
