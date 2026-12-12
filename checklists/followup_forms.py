from django import forms

from locations.quality import laboratory_field
from nonconformance.forms import RevisionForm, TextAreaField
from nonconformance.models import Severity
from taxonomy import terms

from . import followups


def _category_label(category):
    parts = [category.parent.name, category.name]
    if category.is_restricted:
        parts.append("Restricted")
    if category.is_complaint:
        parts.append("Complaint")
    parts.append(category.get_default_priority_display())
    if category.default_team:
        parts.append(category.default_team.name)
    return " · ".join(parts)


class TicketForm(RevisionForm):
    category = forms.TypedChoiceField(
        coerce=int,
        help_text="The category sets visibility, priority and routing.",
    )
    subject = forms.CharField(max_length=120)
    note = TextAreaField(
        label="Internal note", max_length=4000, widget=forms.Textarea(attrs={"rows": 5})
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        categories = list(followups.categories().select_related("default_team"))
        self.fields["category"].choices = [
            ("", "Choose a category"),
            *((category.pk, _category_label(category)) for category in categories),
        ]
        self.category_terms = forms.HiddenInput().render(terms.FIELD, terms.drawn(categories))
        self.has_categories = bool(categories)


class NonconformanceForm(RevisionForm):
    title = forms.CharField(max_length=160)
    description = TextAreaField(
        label="What happened", max_length=4000, widget=forms.Textarea(attrs={"rows": 5})
    )
    severity = forms.ChoiceField(
        choices=[("", "Choose a severity"), *Severity.choices],
        help_text="Use the severity defined by your laboratory.",
    )
    laboratory = laboratory_field()
