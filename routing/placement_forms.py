"""Placement controls built only from the current administrator directory."""

from django import forms

from core.forms import REASON_HELP, SearchFilter

from .placement import Definition
from .placement_import import MAX_BYTES, MAX_ROWS


class ConditionChoice(forms.ChoiceField):
    # Never quote a now protected value in a validation error.
    default_error_messages = {"invalid_choice": "Choose an available value."}

    def prepare_value(self, value):
        # Do not silently widen an outdated condition to the first (Any)
        # option. The placeholder belongs only to the widget, so a resubmission
        # still requires the administrator to choose a valid replacement.
        if value and not self.valid_value(value):
            self.widget.choices = [*self.choices, ("unavailable", "Unavailable condition")]
            return "unavailable"
        return value


class PlacementFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False,
        choices=[
            ("", "All rules"),
            ("active", "Active"),
            ("review", "Needs review"),
            ("retired", "Retired"),
        ],
    )


def _options(directory, keys):
    # A single select per condition prevents pairing a country with a region, a
    # category with its group, or an answer with the wrong field.
    for key in keys:
        field = directory.catalog[key]
        for value, label in field.choices:
            yield f"{key}:{value}", f"{field.label} · {label}"


def _answer(value):
    field, _, answer = value.partition(":")
    return {"field": field, "answer": answer}


class TrialForm(forms.Form):
    category = forms.ChoiceField()
    country = forms.ChoiceField(required=False)
    answer = ConditionChoice(label="Form answer", required=False)

    def __init__(self, *args, directory, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].choices = [
            ("", "Choose a category"),
            *directory.catalog["category"].choices,
        ]
        self.fields["country"].choices = [
            ("", "No country recorded"),
            *directory.catalog["country"].choices,
        ]
        self.fields["answer"].choices = [
            ("", "No answer recorded"),
            *_options(directory, directory.answer_categories),
        ]

    def arguments(self):
        return {
            "country": self.cleaned_data["country"],
            "category": self.cleaned_data["category"],
            **_answer(self.cleaned_data["answer"]),
        }


class PlacementForm(forms.Form):
    name = forms.CharField(max_length=120)
    place = ConditionChoice(label="Country or region", required=False)
    scope = ConditionChoice(label="Category or group", required=False)
    answer = ConditionChoice(
        label="Form answer",
        required=False,
        help_text="Choose one value from a choice field for this category or group.",
    )
    team = forms.ChoiceField(label="Team and laboratory")
    reason = forms.CharField(max_length=1000, widget=forms.Textarea, help_text=REASON_HELP)
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)

    def __init__(self, *args, directory, revision=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["place"].choices = [
            ("", "Any country or region"),
            *_options(directory, ("region", "country")),
        ]
        self.fields["scope"].choices = [
            ("", "Any category"),
            *_options(directory, ("group", "category")),
        ]
        self.fields["answer"].choices = [
            ("", "Any answer"),
            *_options(directory, directory.answer_categories),
        ]
        self.fields["team"].choices = [
            ("", "Choose a team"),
            *((pk, f"{team.name} · {team.laboratory}") for pk, team in directory.teams.items()),
        ]
        if not revision:
            del self.fields["expected_revision"]
            return

        self.initial.update(
            name=revision.name, team=str(revision.team_id), expected_revision=revision.number
        )
        for test in revision.conditions["all"]:
            key = test["field"]
            if key.startswith("answer."):
                name = "answer"
            else:
                name = "place" if key in ("country", "region") else "scope"
            field = self.fields[name]
            value = f"{key}:{test['value']}"
            # A removed or protected choice must neither be shown nor silently
            # become a wildcard when the administrator edits another setting.
            if not field.valid_value(value) or (
                "kind" in test and test["kind"] != directory.catalog[key].kind
            ):
                value = "unavailable"
                field.help_text = "Choose a replacement or explicitly select any value."
            self.initial[name] = value

    def definition(self):
        data = self.cleaned_data
        conditions = {}
        for name in ("place", "scope"):
            if data[name]:
                key, value = data[name].split(":", 1)
                conditions[key] = value
        return Definition(
            name=data["name"], team=data["team"], **conditions, **_answer(data["answer"])
        )


class UploadForm(forms.Form):
    file = forms.FileField(
        label="CSV file (UTF-8)",
        help_text=f"Up to {MAX_BYTES // 1024**2} MiB and {MAX_ROWS:,} data rows.",
        widget=forms.ClearableFileInput(attrs={"accept": ".csv,text/csv"}),
    )
    reason = forms.CharField(required=False, max_length=1000, widget=forms.HiddenInput)

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > MAX_BYTES:
            raise forms.ValidationError(f"Choose a CSV file of at most {MAX_BYTES // 1024**2} MiB.")
        return upload.read(MAX_BYTES + 1)


class ConfirmForm(forms.Form):
    step = forms.CharField(initial="confirm", widget=forms.HiddenInput)
    token = forms.CharField(max_length=32, widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for import", max_length=1000, widget=forms.Textarea, help_text=REASON_HELP
    )
