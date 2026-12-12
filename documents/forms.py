"""Forms of the controlled documents module (documents.views)."""

from django import forms
from django.core.exceptions import PermissionDenied
from django.http import Http404

from attachments.forms import AttachmentsField
from core import history
from core.change_reasons import reason_field
from core.concurrency import one_reading
from core.forms import SearchFilter, StaffChoiceField, StyledForm
from core.lookups import RemoteSelect, role_holders
from core.signing_forms import SigningForm as BaseSigningForm
from locations import quality
from locations.models import PerformingLaboratory
from teams.models import Team

from . import reading, services
from .models import READING_ROLE_CHOICES, REVIEW_MONTHS_MOST, DocumentType, ReviewOutcome

DATE = {"type": "date"}
NO_PASSWORD_TO_SIGN = (
    "Your account has no password to sign with, so this approval cannot be signed. Set a "
    "password on Change password first."
)
NO_PASSWORD_TO_SIGN_REVIEW = (
    "Your account has no password to sign with, so this review cannot be signed. Set a "
    "password on Change password first."
)
# The default view, Current, is the empty value: a chip and Clear all show only for a view that
# differs from it (core.grids.active_filters leaves out empty values).
SHOW_CURRENT = ""
SHOW_REVIEW = "review"
SHOW_APPROVE = "approve"
SHOW_OVERDUE = "overdue"
SHOW_UPCOMING = "upcoming"
SHOW_RETIRED = "retired"
SHOW_ALL = "every"
SHOW_DUE = "due"
READING_YES = "yes"
READING_NO = "no"
READING_CHOICES = [
    (READING_YES, "Yes, people need to read it"),
    (READING_NO, "No new reading needed"),
]


class DocumentFilter(SearchFilter):
    laboratory = quality.laboratory_filter()
    show = forms.ChoiceField(
        required=False,
        label="Show",
        choices=[
            (SHOW_CURRENT, "Current"),
            (SHOW_REVIEW, "In review"),
            (SHOW_APPROVE, "For me to approve"),
            (SHOW_DUE, "Review due"),
            (SHOW_OVERDUE, "Review overdue"),
            (SHOW_UPCOMING, f"Review due within {services.REVIEW_DUE_DAYS} days"),
            (SHOW_RETIRED, "Retired"),
            (SHOW_ALL, "All"),
        ],
    )
    doc_type = forms.ChoiceField(
        required=False, label="Type", choices=[("", "Any type"), *DocumentType.choices]
    )
    owner_team = forms.ModelChoiceField(
        required=False,
        label="Owner team",
        queryset=Team.objects.order_by("name", "pk"),
        empty_label="Any team",
    )


class TextAreaField(forms.CharField):
    """A text area's value with its line breaks as one character each, as the browser counts them
    against the field's limit: a browser sends each line break of a submitted page as CR LF, which
    would otherwise count twice."""

    def to_python(self, value):
        value = super().to_python(value)
        return value.replace("\r\n", "\n").replace("\r", "\n") if value else value


def _reason(label="Reason", help_text="Kept with the change in the document's history."):
    return TextAreaField(
        label=label,
        max_length=services.TEXT_LIMIT,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=help_text,
    )


def _teams():
    return Team.objects.filter(is_active=True).order_by("name", "pk")


class DocumentForm(StyledForm, forms.Form):
    """Add a document or edit its details."""

    laboratory_help = (
        "Choose where the document applies before assigning it for reading or signing it."
    )
    number = forms.CharField(
        max_length=40,
        help_text="The laboratory's own number, such as SOP-CHEM-012. It cannot be changed later.",
    )
    title = forms.CharField(max_length=200)
    doc_type = forms.ChoiceField(
        label="Type",
        choices=[("", "Choose a type"), *DocumentType.choices],
        help_text=(
            "The type determines who can approve versions and cannot change later. "
            "Choose Instruction for clients only for files that signed-in users from every "
            "active client organization can download once in effect."
        ),
    )
    owner_team = forms.ModelChoiceField(
        label="Owner team",
        queryset=Team.objects.none(),
        empty_label="Choose a team",
        help_text="The team responsible for the document's content.",
    )
    laboratory = quality.laboratory_field()
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1, required=False)
    reason = reason_field()

    def __init__(self, *args, document=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner_team"].queryset = _teams()
        if document:
            del self.fields["number"]
            del self.fields["doc_type"]
            if document.doc_type == DocumentType.CLIENT_INSTRUCTION:
                self.fields["title"].help_text = (
                    "Clients see the title signed at approval. To show a new title, upload "
                    "a new version and have it approved, then set its effective date."
                )
            self.fields["expected_revision"].required = True
            self.configure_laboratory(document)
        else:
            del self.fields["reason"]
            self.fields["laboratory"].help_text = self.laboratory_help

    def configure_laboratory(self, document):
        field = self.fields["laboratory"]
        self.initial["laboratory"] = document.laboratory_id
        field.queryset = self.base_fields["laboratory"].queryset
        quality.include_current(field, document.laboratory_id)
        refusal = services.laboratory_refusal(document)
        field.disabled = bool(refusal)
        field.help_text = refusal or self.laboratory_help

    def clean_laboratory(self):
        field = self.fields["laboratory"]
        if field.disabled and "laboratory" in self.data:
            if self.data["laboratory"] != str(self.initial["laboratory"] or ""):
                raise forms.ValidationError(field.help_text)
        return self.cleaned_data["laboratory"]


class VersionForm(StyledForm, forms.Form):
    """Upload a version as a draft (services.add_version)."""

    upload = AttachmentsField(
        label="File",
        required=True,
        single=True,
        help_text="The document as it will be used: a PDF is easiest to read on a phone. One file.",
    )
    label = forms.CharField(
        label="Version",
        max_length=20,
        help_text="As the document itself names it, such as 3 or 2.1.",
    )
    change_summary = TextAreaField(
        label="Change summary",
        max_length=services.TEXT_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="What changed from the version before and why, or First issue. "
        "Kept in the history.",
    )
    needs_reading = forms.ChoiceField(
        label="Do people need to read this version?",
        choices=READING_CHOICES,
        initial=READING_YES,
        required=False,
        widget=forms.RadioSelect,
        help_text="Choose No only for a change that does not change the work, such as a corrected "
        "spelling or layout, and say so in the change summary. Shown to the approver, who signs "
        "it with the version. It cannot be changed later.",
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)

    def clean_needs_reading(self):
        """True unless No is chosen: a form sent without the question, such as one drawn before
        it was asked, records yes."""
        return self.cleaned_data.get("needs_reading") != READING_NO

    def clean_upload(self):
        files = self.cleaned_data.get("upload") or []
        if len(files) != 1:
            raise forms.ValidationError("Choose one file.")
        return files[0]


class RevisionForm(StyledForm, forms.Form):
    """Send a draft for approval (services.submit_version)."""

    reason = reason_field()
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)


class WithdrawForm(StyledForm, forms.Form):
    reason = _reason(
        help_text="Why this version will not be used. Kept with the version, which stays on "
        "record as Withdrawn."
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)


class ScheduleForm(StyledForm, forms.Form):
    effective_from = forms.DateField(
        label="Effective from",
        widget=forms.DateInput(attrs=DATE, format="%Y-%m-%d"),
        help_text=f"Today or a later day, at most {services.MOST_DAYS_AHEAD} days ahead. The "
        "version in effect now is retired that day.",
    )
    reason = reason_field()
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)


class RetireForm(StyledForm, forms.Form):
    retired_on = forms.DateField(
        label="Retire from",
        widget=forms.DateInput(attrs=DATE, format="%Y-%m-%d"),
        help_text=f"Today or a later day, at most {services.MOST_DAYS_AHEAD} days ahead. From "
        "that day the document has no version in effect.",
    )
    reason = _reason(help_text="Why the document is no longer used. Kept with the document.")
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)


class ReviewPeriodForm(StyledForm, forms.Form):
    """Set or clear the review period (services.set_review_period)."""

    review_months = forms.IntegerField(
        label="Review period, in months",
        required=False,
        min_value=1,
        max_value=REVIEW_MONTHS_MOST,
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
        help_text=f"How often the version in effect is reviewed: 1 to {REVIEW_MONTHS_MOST} months, "
        "such as 12 or 24. Leave it empty for no review period.",
    )
    reason = _reason(help_text="Why the review period is set or changed. Kept in the history.")
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    # The version in effect the form showed (0 for none): services.set_review_period refuses the
    # save as stale when another is in effect by then.
    shown_version = forms.IntegerField(widget=forms.HiddenInput, required=False, min_value=0)


class SigningForm(BaseSigningForm):
    """The locked document revision and the facts shown to the signer."""

    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    shown_digest = forms.CharField(widget=forms.HiddenInput, min_length=64, max_length=64)

    def bind_history(self, family, pk, *, kinds=None):
        try:
            with one_reading():
                return super().bind_history(family, pk, kinds=kinds)
        except Http404, PermissionDenied:
            if self.is_bound:
                self.refused()
            raise

    def redraw_history(self, family, pk):
        """Keep other answers while displaying a new signing preview after refusal."""
        self.signing_history = history.read_history(
            self.request.user, family, pk, kinds=(self.signing_kind,)
        )
        self.data[self.add_prefix("history_boundary")] = self.signing_history.boundary


class ApproveForm(SigningForm):
    """Approve a version and sign it (services.approve_version)."""

    reason = reason_field()
    signing_kind = "document_approval"
    no_password = NO_PASSWORD_TO_SIGN
    password_help = (
        "Signing asks for your password each time. An approval cannot be changed or taken back."
    )
    password_required = "Enter your password to sign this approval."


class ReturnForm(SigningForm):
    signing_kind = "document_approval"
    reason = _reason(help_text="What needs to change. Your reason is part of the signed return.")


class ReviewForm(SigningForm):
    """Review the version in effect and sign the review (services.review_version)."""

    signing_kind = "document_review"
    password_help = (
        "Signing asks for your password each time. A review cannot be changed or taken back."
    )
    password_required = "Enter your password to sign this review."
    no_password = NO_PASSWORD_TO_SIGN_REVIEW

    outcome = forms.ChoiceField(
        label="What the review found",
        choices=ReviewOutcome.choices,
        widget=forms.RadioSelect,
        error_messages={"required": "Choose what the review found."},
    )
    note = TextAreaField(
        label="Note",
        required=False,
        max_length=services.TEXT_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="What you reviewed and found. Required when a revision is needed: say what "
        "needs to change.",
    )
    reason = reason_field()
    field_order = ["outcome", "note", "reason"]

    def clean(self):
        cleaned = super().clean()
        if (
            cleaned.get("outcome") == ReviewOutcome.REVISION_NEEDED
            and not (cleaned.get("note") or "").strip()
        ):
            self.add_error("note", "Say what needs to change.")
        return cleaned


# ------------------------------------------------------------------------------ reading

SHOW_TO_READ = ""
SHOW_ACKNOWLEDGED = "acknowledged"
SHOW_LAPSED = "lapsed"


class ToReadFilter(SearchFilter):
    """The To read list's view (documents.views.to_read): what is waiting (the default), what the
    person acknowledged, or what lapsed."""

    show = forms.ChoiceField(
        required=False,
        label="Show",
        choices=[
            (SHOW_TO_READ, "To read"),
            (SHOW_ACKNOWLEDGED, "Acknowledged"),
            (SHOW_LAPSED, "Lapsed"),
        ],
    )
    laboratory = quality.laboratory_filter()


class ReaderFilter(StyledForm, forms.Form):
    laboratory = quality.LaboratoryChoice(
        label="Reader’s current laboratory",
        empty_label="All readers",
        required=False,
        queryset=PerformingLaboratory.objects.all(),
    )


class ReaderPicker(RemoteSelect):
    document_id = None

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        if self.document_id is not None:
            attrs["data-vr-lookup"] += f"?reading_for={self.document_id}"
        return attrs


class AssignForm(StyledForm, forms.Form):
    """Assign a document for reading to a team, a laboratory role or a person
    (documents.reading.assign)."""

    team = forms.ModelChoiceField(
        label="Team",
        required=False,
        queryset=Team.objects.none(),
        empty_label="No team",
        help_text="Its members as they stand at each moment: someone who joins it later is asked "
        "too.",
        error_messages={"invalid_choice": "Choose an active team."},
    )
    role = forms.ChoiceField(
        label="Role",
        required=False,
        choices=[("", "No role"), *READING_ROLE_CHOICES],
        help_text="The people given this role on their account, as they stand at each moment: "
        "someone given it later is asked too.",
        error_messages={"invalid_choice": reading.CHOOSE_ROLE},
    )
    person = StaffChoiceField(
        label="Person",
        required=False,
        empty_label="No person",
        widget=ReaderPicker("role-holders"),
        help_text="One member of staff, by name. Choose a team, a role or a person.",
        error_messages={"invalid_choice": "Choose an active staff account."},
    )
    reason = reason_field()
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)

    def __init__(self, *args, document=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.configure_targets(document)

    def configure_targets(self, document):
        teams = _teams()
        if document is not None and document.laboratory_id is not None:
            teams = teams.filter(laboratory_id=document.laboratory_id)
        self.fields["team"].queryset = teams
        person = self.fields["person"]
        person.queryset = reading.reader_choices(role_holders(), document).order_by(
            "first_name", "last_name", "username"
        )
        person.widget.document_id = document.pk if document else None

    def clean(self):
        cleaned = super().clean()
        chosen = [cleaned.get("team"), cleaned.get("role") or None, cleaned.get("person")]
        if sum(1 for target in chosen if target is not None) > 1:
            raise forms.ValidationError(reading.ASSIGN_ONE)
        target_errors = {"person", "team", "role"}.intersection(self.errors)
        if all(target is None for target in chosen) and not target_errors:
            raise forms.ValidationError(reading.ASSIGN_NONE)
        return cleaned


class RemoveAssignmentForm(StyledForm, forms.Form):
    reason = _reason(
        help_text="Why the document is no longer assigned to them. Kept in the document's history. "
        "Requests already made stay on record."
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)


class AcknowledgeForm(SigningForm):
    """Sign the version in effect against the current document revision."""

    reason = reason_field()
    signing_kind = "document_reading"
    password_help = "An acknowledgement cannot be changed or taken back."
    password_required = "Enter your password to sign this acknowledgement."
    no_password = reading.NO_PASSWORD_TO_SIGN
