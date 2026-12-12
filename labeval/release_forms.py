"""One exception, readiness entry or software release signature per submission."""

from django import forms

from core.change_reasons import reason_field
from core.forms import StyledForm

from . import exceptions, release
from .models import ExceptionResolution, ReleaseDecision, TestRun
from .register_forms import NoteField
from .signing_forms import SoftwareSigningForm


class EntryForm(StyledForm, forms.Form):
    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class RunField(forms.ModelChoiceField):
    def label_from_instance(self, run):
        return f"{run} · {run.test.title} · Plan {run.test.plan.number}"


class ExceptionForm(EntryForm):
    failure = RunField(
        label="Failed run",
        queryset=TestRun.objects.none(),
        required=False,
        empty_label="Other unexpected event",
        help_text="Select a failed run to keep the first result with this exception.",
    )
    happened = NoteField(label="What happened")
    effect = NoteField(label="Effect on use")
    reason = reason_field(help_text="Explain why this needs a separate exception record.")

    def __init__(self, *args, version, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["failure"].queryset = exceptions.failures_without_exception(version)


class ResolutionForm(EntryForm):
    outcome = forms.ChoiceField(
        label="Resolution",
        choices=[("", "Choose a resolution"), *ExceptionResolution.Outcome.choices],
        help_text="Give the correction and retest, or the reason for acceptance.",
    )
    correction = NoteField(required=False)
    retest = RunField(
        label="Passing retest",
        queryset=TestRun.objects.none(),
        required=False,
        empty_label="No retest selected",
        help_text="For a correction, select a later passing run of this test or its revision.",
    )
    retest_note = NoteField(label="Retest notes", required=False)
    reason = reason_field(label="Reason for acceptance", required=False)
    limits = NoteField(
        label="Limits on use",
        required=False,
        help_text="Any limits you record here require approval with limits for release.",
    )

    def __init__(self, *args, issue, **kwargs):
        super().__init__(*args, **kwargs)
        if issue.failure_id:
            self.fields["retest"].queryset = exceptions.retests(issue)
        else:
            del self.fields["retest"]
            self.fields[
                "retest_note"
            ].help_text = "For a correction, describe the retest and its result."


class ItemForm(EntryForm):
    question = forms.CharField(
        label="Readiness item",
        max_length=300,
        help_text="What does your laboratory need to check before using this version?",
    )
    reason = reason_field(help_text="Explain why this check belongs on the readiness list.")


class AnswerForm(EntryForm):
    note = NoteField(label="Answer", help_text="Record what you checked and what you found.")
    reason = reason_field(help_text="Explain why you are recording this answer.")

    def __init__(self, *args, prior, **kwargs):
        super().__init__(*args, **kwargs)
        if prior:
            self.initial["note"] = prior.note
            self.fields["reason"].label = "Reason for correction"
            self.fields["reason"].help_text = "Explain why the answer needs a correction."


class DecisionForm(SoftwareSigningForm):
    signing_kind = "eval_release"
    password_help = "Enter your password again. Each signature is permanent."
    password_required = "Enter your password to sign this decision."
    capacity = forms.ChoiceField(label="Sign as", widget=forms.RadioSelect)
    outcome = forms.ChoiceField(
        label="Decision",
        choices=ReleaseDecision.Outcome.choices,
        widget=forms.RadioSelect,
    )
    reason = reason_field(label="Reason for the decision")
    limits = NoteField(
        label="Limits on use",
        required=False,
        help_text="For limited approval, include all limits from accepted exceptions.",
    )

    def __init__(self, *args, roles, decision, facts, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["capacity"].choices = [(role, role.label) for role in roles]
        if len(roles) == 1:
            self.initial["capacity"] = roles[0]
        if decision:
            for name in ("outcome", "reason", "limits"):
                del self.fields[name]
        elif facts:
            allowed = ReleaseDecision.Outcome
            if release.gaps(facts):
                self.fields["outcome"].choices = [(allowed.REJECTED, allowed.REJECTED.label)]
            elif release.requires_limits(facts):
                self.fields["outcome"].choices = [
                    (choice, choice.label) for choice in (allowed.LIMITED, allowed.REJECTED)
                ]

    def clean(self):
        data = super().clean()
        if "outcome" not in self.fields and any(
            name in self.data for name in ("outcome", "reason", "limits")
        ):
            raise forms.ValidationError("A second signature cannot change the proposed decision.")
        if data.get("outcome") == ReleaseDecision.Outcome.LIMITED:
            if not data.get("limits"):
                self.add_error("limits", "State all limits on use.")
        elif data.get("limits"):
            self.add_error("limits", "Only approval with limits can include limits.")
        return data
