from django import forms

from attachments.forms import AttachmentsField
from core.change_reasons import reason_field
from core.forms import StyledForm

from .models import Requirement, ValidationTest
from .register_forms import NoteField
from .testing import matching_requirements


class TestForm(StyledForm, forms.Form):
    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    source = forms.IntegerField(min_value=1, required=False, widget=forms.HiddenInput)
    title = forms.CharField(label="Test name", max_length=200)
    requirements = forms.ModelMultipleChoiceField(
        queryset=Requirement.objects.none(),
        help_text="Choose one or more requirements marked for a laboratory test.",
    )
    kind = forms.ChoiceField(
        label="Test type",
        choices=ValidationTest.Kind.choices,
        help_text="For a script, enter steps and expected results. "
        "For exploratory work, enter only what you examine.",
    )
    steps = NoteField(label="Steps", required=False)
    expected = NoteField(label="Expected results", required=False)
    scope = NoteField(label="What you examine", required=False)
    reason = reason_field(help_text="Explain why this test is needed.")

    def __init__(self, *args, plan, source=None, **kwargs):
        super().__init__(*args, **kwargs)
        choices = plan.requirements.filter(method=Requirement.Method.TEST)
        self.fields["requirements"].queryset = choices
        if source:
            self.initial.update(
                source=source.pk,
                title=source.title,
                kind=source.kind,
                steps=source.steps,
                expected=source.expected,
                scope=source.scope,
                requirements=matching_requirements(plan, source),
            )


class RunForm(StyledForm, forms.Form):
    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    actual = NoteField(
        label="Actual result",
        help_text="Describe what you found, including any unexpected behavior.",
    )
    passed = forms.TypedChoiceField(
        label="Outcome",
        choices=[("", "Choose an outcome"), ("pass", "Passed"), ("fail", "Failed")],
        coerce=lambda value: value == "pass",
    )
    files = AttachmentsField(
        label="Evidence",
        help_text="Attach screenshots, exports or output from your tools. "
        "Save logs as plain text (.txt).",
    )
    reason = reason_field(
        help_text="Explain why you ran this test, such as a planned check or retest."
    )


class CorrectionForm(RunForm):
    reason = reason_field(
        label="Reason for correction",
        help_text="Explain what was wrong with this entry. Record a retest as a new run.",
    )
