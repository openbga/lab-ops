from django import forms

from .forms import StyledForm


class RevisionComparison(StyledForm, forms.Form):
    earlier = forms.TypedChoiceField(
        label="Earlier revision",
        coerce=int,
        error_messages={"invalid_choice": "Choose a listed revision."},
    )
    later = forms.TypedChoiceField(
        label="Later revision",
        coerce=int,
        error_messages={"invalid_choice": "Choose a listed revision."},
    )

    def __init__(self, data, revisions):
        choices = [(entry.number, f"Revision {entry.number}") for entry in revisions]
        super().__init__(
            data,
            initial={"earlier": revisions[-2].number, "later": revisions[-1].number},
        )
        self.fields["earlier"].choices = choices
        self.fields["later"].choices = choices

    def clean(self):
        values = super().clean()
        earlier, later = values.get("earlier"), values.get("later")
        if earlier is not None and later is not None and earlier >= later:
            self.add_error("later", "Choose a revision after the earlier revision.")
        return values
