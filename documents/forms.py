"""Forms of the controlled documents module (documents.views)."""

from django import forms
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation
from attachments.forms import AttachmentsField
from audit_review.review_forms import NO_PASSWORD, signing_refusal
from core.forms import SearchFilter, StaffChoiceField, StyledForm
from core.lookups import RemoteSelect, role_holders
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
    """Add a document (services.create_document) or edit its title and owner team
    (services.edit_document, `editing`)."""

    number = forms.CharField(
        max_length=40,
        help_text="The laboratory's own number, such as SOP-CHEM-012. It cannot be changed later.",
    )
    title = forms.CharField(max_length=200)
    doc_type = forms.ChoiceField(
        label="Type",
        choices=[("", "Choose a type"), *DocumentType.choices],
        help_text="Who may approve its versions depends on the type. It cannot be changed later.",
    )
    owner_team = forms.ModelChoiceField(
        label="Owner team",
        queryset=Team.objects.none(),
        empty_label="Choose a team",
        help_text="The team responsible for the document's content.",
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1, required=False)

    def __init__(self, *args, editing=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner_team"].queryset = _teams()
        if editing:
            del self.fields["number"]
            del self.fields["doc_type"]
            self.fields["expected_revision"].required = True


class VersionForm(StyledForm, forms.Form):
    """Upload a version as a draft (services.add_version)."""

    upload = AttachmentsField(
        label="File",
        required=True,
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
        help_text="What changed from the version before, or First issue.",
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
    """A change with nothing to enter (services.submit_version)."""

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


class SigningForm(StyledForm, forms.Form):
    """A form signed with the password entered again (core.signoffs). The password is asked for
    at each signing, and checked only once everything else on the form is accepted
    (check_password)."""

    password_help = ""
    password_required = ""
    no_password = NO_PASSWORD_TO_SIGN

    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    # services.digest_shown of what the form showed, the signer's name included.
    shown_digest = forms.CharField(widget=forms.HiddenInput, required=False, max_length=64)

    def __init__(self, *args, request=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.request = request
        field = confirmation.password_field()
        field.help_text = self.password_help
        field.error_messages["required"] = self.password_required
        self.fields[confirmation.PASSWORD_FIELD] = field
        if self.request is not None:
            confirmation.mark_sensitive(self.request)

    @property
    def password(self):
        return self[confirmation.PASSWORD_FIELD]

    @sensitive_variables()
    def full_clean(self):
        return super().full_clean()

    @sensitive_variables()
    def check_password(self):
        """Once every other field is accepted: whether the password entered is accepted (the
        refusal is added to its field). False without checking it when anything else is
        refused."""
        name = confirmation.PASSWORD_FIELD
        if not self.is_valid():
            return False
        refusal = signing_refusal(self.request, self.cleaned_data.pop(name, ""))
        if refusal == NO_PASSWORD:
            refusal = self.no_password
        if refusal:
            self.add_error(name, refusal)
            return False
        self.checked_hash = getattr(self.request, confirmation.CHECKED, None)
        return True


class ApproveForm(SigningForm):
    """Approve a version and sign it (services.approve_version)."""

    password_help = (
        "Signing asks for your password each time. An approval cannot be changed or taken back."
    )
    password_required = "Enter your password to sign this approval."


class ReviewForm(SigningForm):
    """Review the version in effect and sign the review (services.review_version)."""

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
    field_order = ["outcome", "note"]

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
        widget=RemoteSelect("role-holders"),
        help_text="One member of staff, by name. Choose a team, a role or a person.",
        error_messages={"invalid_choice": "Choose an active staff account."},
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["team"].queryset = _teams()
        self.fields["person"].queryset = role_holders().order_by(
            "first_name", "last_name", "username"
        )

    def clean(self):
        cleaned = super().clean()
        chosen = [cleaned.get("team"), cleaned.get("role") or None, cleaned.get("person")]
        if sum(1 for target in chosen if target is not None) > 1:
            raise forms.ValidationError(reading.ASSIGN_ONE)
        if all(target is None for target in chosen) and not self.errors:
            raise forms.ValidationError(reading.ASSIGN_NONE)
        return cleaned


class RemoveAssignmentForm(StyledForm, forms.Form):
    reason = _reason(
        help_text="Why the document is no longer assigned to them. Kept in the document's history. "
        "Requests already made stay on record."
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)


class AcknowledgeForm(SigningForm):
    """Acknowledge the version in effect and sign it (documents.reading.acknowledge). The form
    checks what it showed (shown_digest), not the document's revision."""

    password_help = (
        "Signing asks for your password each time. An acknowledgement cannot be changed or taken "
        "back."
    )
    password_required = "Enter your password to sign this acknowledgement."
    no_password = reading.NO_PASSWORD_TO_SIGN

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        del self.fields["expected_revision"]
