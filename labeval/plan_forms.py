"""A draft plan, one requirement at a time, and the approval of the whole revision."""

from django import forms

from attachments.forms import AttachmentsField
from core.change_reasons import reason_field
from core.forms import REASON_HELP, StyledForm

from .models import Requirement, RiskLevel
from .plans import EVIDENCE_METHODS
from .register_forms import NoteField
from .signing_forms import SoftwareSigningForm


class DraftForm(StyledForm, forms.Form):
    revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)


class PlanForm(DraftForm):
    approach = NoteField(
        label="Testing approach",
        required=False,
        help_text="Describe the checks these risks call for, or use individual requirements.",
    )

    reason = reason_field(help_text="Explain why you are starting or changing this plan.")


class RequirementForm(DraftForm):
    description = NoteField(
        label="Requirement",
        help_text="What must the software do for your laboratory?",
    )
    risk_level = forms.ModelChoiceField(
        queryset=RiskLevel.objects.filter(is_active=True), empty_label="Choose a risk level"
    )
    method = forms.ChoiceField(
        label="How to check it", choices=[("", "Choose a method"), *Requirement.Method.choices]
    )
    rationale = NoteField(
        label="Reason or test notes",
        required=False,
        help_text="Explain why you accept the evidence or need no test. For a laboratory test, "
        "notes about what to check are optional.",
    )
    evidence = AttachmentsField(
        label="Evidence file",
        help_text="Attach one file for supplier evidence or an earlier validation only. "
        "Keep real patient information out of files, names and notes.",
    )

    reason = reason_field(help_text="Explain why this requirement is needed.")

    def __init__(self, *args, item=None, editing=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.item = item
        if item or editing:
            self.fields["reason"].label = "Reason for change"
            self.fields["reason"].help_text = REASON_HELP
            if item and item.evidence_id:
                self.fields["evidence"].help_text += (
                    " Leave blank to keep the current file. Choosing a laboratory test or no test "
                    "removes the file from this draft."
                )

    def clean_evidence(self):
        files = self.cleaned_data["evidence"]
        if len(files) > 1:
            raise forms.ValidationError("Choose one file for this requirement.")
        return files[0] if files else None

    def clean(self):
        data = super().clean()
        method = data.get("method")
        if not method:
            return data
        if method != Requirement.Method.TEST and "rationale" in data and not data["rationale"]:
            self.add_error("rationale", "Explain why you accept this evidence or need no test.")
        if "evidence" in data:
            if method in EVIDENCE_METHODS:
                if not data["evidence"] and not (self.item and self.item.evidence_id):
                    self.add_error("evidence", "Attach the evidence you are relying on.")
            elif data["evidence"]:
                self.add_error("evidence", "Attach a file only for supplier or earlier evidence.")
        return data


class RemoveForm(DraftForm):
    reason = reason_field(help_text="Explain why this requirement no longer belongs in the plan.")


class PlanApprovalForm(SoftwareSigningForm):
    signing_kind = "eval_plan"
    reason = reason_field(help_text="Explain why the plan is ready to approve.")
