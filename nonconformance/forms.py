"""Forms of the nonconformance pages. They collect and shape input; every rule on a change
(who may make it, required values, dates, the record's state) is checked again in
nonconformance.services, whose refusals the views show on these forms."""

from django import forms

from attachments.forms import AttachmentsField
from core.change_reasons import reason_field
from core.forms import SearchFilter, StaffChoiceField, StyledForm
from core.signing_forms import SigningForm
from links.models import NON_PERSON_TYPES, ExternalSystem
from locations.quality import UNCHANGED, include_current, laboratory_field, laboratory_filter

from .models import (
    ACTIVE_STATUSES,
    ActionStatus,
    ClientNotice,
    Effectiveness,
    Impact,
    LinkRole,
    Severity,
    Source,
    Status,
)

NO_PATIENT_DATA = (
    "Refer to an order, sample or ticket number. Do not enter patient names or identifiers."
)
STATUS_LABELS = dict(Status.choices)
NO_PASSWORD_TO_CLOSE = (
    "Your account has no password to sign with, so this closing cannot be signed. Set a "
    "password on Change password first."
)


class TextAreaField(forms.CharField):
    """A text area's value with its line breaks as one character each, as the browser counts
    them against the field's limit: a browser sends each line break of a submitted form as CR LF,
    which would otherwise count twice. Used on the planned effectiveness check's form; the services
    compare text saved again with what is stored with line breaks written one way
    (services.kept_text), so a value sent either way and unchanged is not a change."""

    def to_python(self, value):
        from .services import one_way

        value = super().to_python(value)
        return one_way(value) if value else value


def _text(label, rows=3, required=True, help_text="", max_length=4000):
    return forms.CharField(
        label=label,
        required=required,
        max_length=max_length,
        help_text=help_text,
        widget=forms.Textarea(attrs={"rows": rows}),
    )


class RevisionForm(StyledForm, forms.Form):
    """Every change carries the record's revision the page showed (a stale save is refused). What
    a session limit keeps of the form keeps that revision too (accounts.kept), so the form given
    back posts the revision it was typed against."""

    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    kept_revision = "expected_revision"


# ------------------------------------------------------------------------------ list filters

SHOW_UNOWNED = "unowned"
SHOW_OPEN, SHOW_MINE, SHOW_CLOSED, SHOW_ALL, SHOW_OVERDUE = "", "mine", "closed", "any", "overdue"


class NonconformanceFilter(SearchFilter):
    laboratory = laboratory_filter()
    show = forms.ChoiceField(
        required=False,
        label="Show",
        choices=[
            (SHOW_OPEN, "Open"),
            (SHOW_MINE, "Mine"),
            (SHOW_UNOWNED, "No owner"),
            (SHOW_CLOSED, "Closed"),
            (SHOW_ALL, "All"),
        ],
    )
    status = forms.ChoiceField(required=False, choices=[("", "Any status"), *Status.choices])
    severity = forms.ChoiceField(required=False, choices=[("", "Any severity"), *Severity.choices])
    source = forms.ChoiceField(required=False, choices=[("", "Any source"), *Source.choices])


class ActionFilter(SearchFilter):
    laboratory = laboratory_filter()
    show = forms.ChoiceField(
        required=False,
        label="Show",
        choices=[
            (SHOW_OPEN, "Open"),
            (SHOW_MINE, "Mine"),
            (SHOW_OVERDUE, "Overdue"),
            (SHOW_ALL, "All"),
        ],
    )
    status = forms.ChoiceField(required=False, choices=[("", "Any status"), *ActionStatus.choices])


# ------------------------------------------------------------------------------ the record


class DetailsFields(StyledForm, forms.Form):
    title = forms.CharField(max_length=160)
    laboratory = laboratory_field()
    description = _text("What happened", rows=5, help_text="What was found, where and when.")
    source = forms.ChoiceField(choices=[("", "Choose where it came from"), *Source.choices])
    severity = forms.ChoiceField(
        choices=[("", "Choose a severity"), *Severity.choices],
        help_text="The laboratory's own grading; its procedures say what each level means.",
    )
    area = forms.CharField(
        required=False,
        max_length=80,
        label="Area or section",
        help_text="Where in the laboratory it happened, in the laboratory's own terms.",
    )


class NonconformanceCreateForm(DetailsFields):
    kept_fetched = ("owner",)  # kept by id, given back while still an active staff account

    containment = _text(
        "Containment",
        required=False,
        help_text="What was done at once to limit the problem.",
    )
    owner = StaffChoiceField(
        required=False,
        label="Owner",
        empty_label="No owner yet",
        help_text="The person who works the record. Leave it empty to choose later.",
    )

    def __init__(self, *args, can_choose_owner=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not can_choose_owner:
            del self.fields["owner"]


class LaboratoryRevisionForm(RevisionForm):
    """Only an explicit blank switches a named laboratory to the whole organization."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        include_current(self.fields["laboratory"], self.initial.get("laboratory"))

    def clean_laboratory(self):
        if self.add_prefix("laboratory") not in self.data:
            return UNCHANGED
        return self.cleaned_data["laboratory"]


class DetailsForm(DetailsFields, LaboratoryRevisionForm):
    reason = reason_field(
        max_length=4000,
        help_text="Why the details are corrected. Kept with the change in the history.",
    )


class OwnerForm(RevisionForm):
    kept_fetched = ("owner",)

    owner = StaffChoiceField(label="Owner", empty_label="Choose a person")
    reason = reason_field(
        max_length=4000,
    )


class StatusForm(RevisionForm):
    status = forms.ChoiceField(label="New status", widget=forms.RadioSelect)
    reason = reason_field(
        max_length=4000,
    )

    def __init__(self, *args, current, **kwargs):
        """`current` is the status the page shows, left out of the choices. A posted form keeps
        every open status as a choice, so a status changed by someone else meanwhile is reported
        by the service as a stale record, with the choice kept, rather than as an invalid choice."""
        super().__init__(*args, **kwargs)
        shown = None if self.is_bound else current
        self.fields["status"].choices = [
            (value, STATUS_LABELS[value]) for value in ACTIVE_STATUSES if value != shown
        ]
        if current == Status.VERIFICATION:
            self.fields[
                "status"
            ].help_text = (
                "Leaving Verification clears the effectiveness check; the history keeps it."
            )


class InvestigationForm(RevisionForm):
    containment = _text(
        "Containment",
        required=False,
        help_text="What was done at once to limit the problem.",
    )
    root_cause = _text("Root cause", required=False, help_text="Why it happened.")
    similar_cases = _text(
        "Similar cases",
        required=False,
        help_text="Whether similar nonconformities exist or could occur, and what was checked.",
    )
    reason = reason_field(
        max_length=4000,
    )


class ImpactForm(RevisionForm):
    kept_fetched = ("client_told_by",)

    def __init__(self, *args, manage_notices=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not manage_notices:
            del self.fields["notice_evidence"]

    impact = forms.ChoiceField(
        label="Decision on reported results", choices=Impact.choices, widget=forms.RadioSelect
    )
    impact_assessment = _text(
        "What was reviewed and the conclusion",
        rows=4,
        help_text="How the results were reviewed and what was concluded. Link the orders, "
        "samples and reports you reviewed under Linked records, each marked affected or not.",
    )
    client_notice = forms.ChoiceField(
        required=False,
        label="Client told",
        choices=[("", "Not recorded"), *ClientNotice.choices],
        widget=forms.RadioSelect,
        help_text="Required when reported results are affected.",
    )
    client_told_on = forms.DateField(
        required=False,
        label="Told on",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    client_told_how = forms.CharField(
        required=False,
        max_length=160,
        label="How",
        help_text="For example a phone call to the practice manager.",
    )
    client_told_by = StaffChoiceField(
        required=False, label="Told by", empty_label="Choose a person"
    )
    notice_evidence = forms.CharField(
        label="Client notice number",
        required=False,
        max_length=22,
        help_text=(
            "For Client told, you can link a notice such as CN-000123 that was in effect "
            "by the date above. Verify who was told. Posting alone does not confirm receipt. "
            "Clear the number to remove the link."
        ),
    )
    reason = reason_field(
        max_length=4000,
    )


class ActionForm(RevisionForm):
    kept_fetched = ("assignee",)

    description = _text("Action", max_length=2000, help_text="What is to be done.")
    assignee = StaffChoiceField(label="Person", empty_label="Choose a person")
    due_on = forms.DateField(
        label="Due date",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="Today or later.",
    )
    reason = reason_field(
        max_length=4000,
    )


class FinishActionForm(RevisionForm):
    note = reason_field(
        label="What was done", help_text="Explain what you did to complete this action."
    )

    def __init__(self, *args, done=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not done:
            self.fields["note"] = reason_field()


class LinkTicketForm(RevisionForm):
    ticket = forms.CharField(
        label="Ticket number",
        max_length=40,
        help_text="For example REQ-000123.",
    )
    reason = reason_field(
        max_length=4000,
    )


class ReasonForm(RevisionForm):
    reason = reason_field(
        max_length=4000,
    )


NO_PERSON_LINKS = (
    "Every staff role reads nonconformances. Link orders, samples, reports, lots and other "
    "records by their number. Patients, research participants and donors cannot be linked here. "
    "Do not put a person's name in a label."
)


class LinkRecordForm(RevisionForm):
    """Link a record in another system (services.link_record). Only the record types that are not
    person-level are offered."""

    kept_fetched = ("system",)

    system = forms.ModelChoiceField(
        queryset=ExternalSystem.objects.none(), empty_label="Choose a system"
    )
    record_type = forms.ChoiceField(
        label="Record type", choices=[("", "Choose a record type"), *NON_PERSON_TYPES]
    )
    identifier = forms.CharField(
        max_length=200,
        help_text="As the source system writes it, such as ORD-000123.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    identifier_scheme = forms.CharField(
        label="Identifier scheme",
        max_length=40,
        required=False,
        help_text="Optional, when the system has several kinds of number (accession, placer "
        "order).",
    )
    display_label = forms.CharField(
        label="Label",
        max_length=120,
        required=False,
        help_text="What staff see. Empty: the identifier, if it has 120 characters or fewer. An "
        "existing link keeps its label.",
    )
    url = forms.CharField(
        label="Address",
        max_length=500,
        required=False,
        widget=forms.URLInput(attrs={"placeholder": "https://"}),
        help_text="Optional https link to the record, on the system's own host. Only for "
        "systems with a base address.",
    )
    role = forms.ChoiceField(
        label="What it is to this nonconformance",
        choices=LinkRole.choices,
        widget=forms.RadioSelect,
        help_text="Involved: where it happened or what it concerns. Reviewed: checked for an "
        "effect on its results, and whether it was affected. Corrected: issued to correct it.",
    )
    reason = reason_field(
        max_length=4000,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["system"].queryset = ExternalSystem.objects.filter(is_active=True)


RELATION_CHOICES = (
    ("related", "Related"),
    ("recurrence_of", "This nonconformance is a recurrence of it"),
    ("recurred_in", "It is a recurrence of this nonconformance"),
)


class RelationForm(RevisionForm):
    """Link another nonconformance (services.add_relation)."""

    other = forms.CharField(
        label="Nonconformance number",
        max_length=40,
        help_text="For example NC-000123.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    relation = forms.ChoiceField(
        label="How they are linked",
        choices=RELATION_CHOICES,
        widget=forms.RadioSelect,
        help_text="A recurrence is the same problem happening again: of the two, the record with "
        "the higher number is the recurrence of the one with the lower number.",
    )
    reason = reason_field(
        max_length=4000,
    )


NO_PATIENT_FILES = (
    "Every staff role can see the files you add. Do not add a file that names a patient or "
    "shows their identifiers. Cover them first, or refer to the order, sample or ticket number "
    "instead."
)


class FilesForm(RevisionForm):
    """Add files to a record (services.add_files): one description for the files chosen."""

    files = AttachmentsField(
        label="Files",
        required=True,
        help_text="Photos, scans, printouts, logs or reports that show what happened or what was "
        "done.",
    )
    description = forms.CharField(
        label="Description",
        max_length=200,
        help_text="What the files show, such as Temperature log for 3 to 4 March.",
    )
    reason = reason_field(
        max_length=4000,
    )


class WithdrawFileForm(RevisionForm):
    reason = reason_field(
        max_length=4000,
        help_text="The file stays listed as Withdrawn with this reason. Only supervisors can "
        "download it, and only when the file is available.",
    )


class EffectivenessForm(RevisionForm):
    result = forms.ChoiceField(
        label="Result", choices=Effectiveness.choices, widget=forms.RadioSelect
    )
    note = reason_field(
        label="What was checked", max_length=4000, help_text="What was checked and what it showed."
    )


class SignedRevisionForm(SigningForm, RevisionForm):
    shown_digest = forms.CharField(widget=forms.HiddenInput, min_length=64, max_length=64)


class CloseForm(SignedRevisionForm):
    history_family = "nc"
    signing_kind = "nc_closing"
    password_help = "A closing cannot be changed or taken back. Reopening keeps it."
    password_required = "Enter your password to sign this closing."
    no_password = NO_PASSWORD_TO_CLOSE
    note = reason_field(
        label="Closing note", max_length=4000, help_text="Why the record can close."
    )


class OpenFromComplaintForm(RevisionForm):
    title = forms.CharField(max_length=160)
    laboratory = laboratory_field()
    description = _text("What happened", rows=5, help_text="What was found, where and when.")
    severity = forms.ChoiceField(
        choices=[("", "Choose a severity"), *Severity.choices],
        help_text="The laboratory's own grading; its procedures say what each level means.",
    )
    area = forms.CharField(
        required=False,
        max_length=80,
        label="Area or section",
        help_text="Where in the laboratory it happened, in the laboratory's own terms.",
    )
    containment = _text(
        "Containment",
        required=False,
        help_text="What was done at once to limit the problem.",
    )
