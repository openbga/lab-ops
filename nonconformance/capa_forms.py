"""Forms of the CAPA pages. They collect and shape input; every rule on a change (who may make it,
required values, dates, the CAPA's state) is checked again in nonconformance.capa_services, whose
refusals the views show on these forms."""

from django import forms

from core.change_reasons import reason_field
from core.forms import SearchFilter, StaffChoiceField, StyledForm
from locations.quality import laboratory_field, laboratory_filter

from .forms import (
    SHOW_ALL,
    SHOW_CLOSED,
    SHOW_MINE,
    SHOW_OPEN,
    SHOW_OVERDUE,
    FilesForm,
    LaboratoryRevisionForm,
    LinkRecordForm,
    RevisionForm,
    SignedRevisionForm,
    TextAreaField,
    WithdrawFileForm,
    _text,
)
from .forms import CloseForm as NonconformanceCloseForm
from .models import (
    WATCH_LIMITS,
    CapaActionKind,
    CapaActionState,
    CapaEffectiveness,
    CapaOrigin,
    CapaStatus,
)

STATUS_LABELS = dict(CapaStatus.choices)
# Statuses the Change status form can move to (capa_services.STATUS_MOVES).
STATUS_MOVES_TO = (
    CapaStatus.OPEN,
    CapaStatus.INVESTIGATING,
    CapaStatus.IMPLEMENTING,
    CapaStatus.EFFECTIVENESS_CHECK,
)
NUMBER_ATTRS = {"autocomplete": "off", "spellcheck": "false"}
# The CAPA actions list's own views: done actions waiting to be verified, and actions with a
# request for more time waiting for a decision.
SHOW_VERIFY_MINE, SHOW_DECIDE_MINE = "verify-mine", "decide-mine"
SHOW_TO_VERIFY, SHOW_EXTENSION = "verify", "extension"
DATE_WIDGET = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


# ------------------------------------------------------------------------------ list filters


class CapaFilter(SearchFilter):
    laboratory = laboratory_filter()
    show = forms.ChoiceField(
        required=False,
        label="Show",
        choices=[
            (SHOW_OPEN, "Open"),
            (SHOW_MINE, "Mine"),
            (SHOW_OVERDUE, "Overdue"),
            (SHOW_CLOSED, "Closed"),
            (SHOW_ALL, "All"),
        ],
    )
    status = forms.ChoiceField(required=False, choices=[("", "Any status"), *CapaStatus.choices])
    origin = forms.ChoiceField(
        required=False, label="Opened for", choices=[("", "Any origin"), *CapaOrigin.choices]
    )


class CapaActionFilter(SearchFilter):
    laboratory = laboratory_filter()
    show = forms.ChoiceField(
        required=False,
        label="Show",
        choices=[
            (SHOW_OPEN, "Open"),
            (SHOW_MINE, "Mine"),
            (SHOW_OVERDUE, "Overdue"),
            (SHOW_TO_VERIFY, "To verify"),
            (SHOW_VERIFY_MINE, "For me to verify"),
            (SHOW_EXTENSION, "More time asked"),
            (SHOW_DECIDE_MINE, "More time for me to decide"),
            (SHOW_ALL, "All"),
        ],
    )
    state = forms.ChoiceField(
        required=False, label="Status", choices=[("", "Any status"), *CapaActionState.choices]
    )
    kind = forms.ChoiceField(
        required=False, label="Kind", choices=[("", "Any kind"), *CapaActionKind.choices]
    )


# ------------------------------------------------------------------------------ the CAPA

PROBLEM_HELP = (
    "What the problem is, or for a preventive action the problem that could happen: what, where, "
    "since when and how it was found."
)


class CapaFields(StyledForm, forms.Form):
    title = forms.CharField(max_length=160)
    laboratory = laboratory_field()
    problem = _text("Problem statement", rows=5, help_text=PROBLEM_HELP)
    origin = forms.ChoiceField(
        label="Opened for",
        choices=[("", "Choose what it is opened for"), *CapaOrigin.choices],
        help_text="Link the nonconformances it answers on its page, whatever it is opened for.",
    )


class CapaCreateForm(CapaFields):
    kept_fetched = ("owner",)

    owner = StaffChoiceField(
        required=False,
        label="Owner",
        empty_label="No owner yet",
        help_text="The person who works the CAPA. Leave it empty to choose later.",
    )


class OpenFromNonconformanceForm(LaboratoryRevisionForm):
    """Start a CAPA from a nonconformance; the revision is the nonconformance's."""

    kept_fetched = ("owner",)

    title = forms.CharField(max_length=160)
    laboratory = laboratory_field()
    problem = _text("Problem statement", rows=5, help_text=PROBLEM_HELP)
    owner = StaffChoiceField(
        required=False,
        label="Owner",
        empty_label="No owner yet",
        help_text="The person who works the CAPA. Leave it empty to choose later.",
    )
    reason = reason_field(
        max_length=4000,
    )

    def __init__(self, *args, can_choose_owner=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not can_choose_owner:
            del self.fields["owner"]


class CapaDetailsForm(CapaFields, LaboratoryRevisionForm):
    reason = reason_field(
        max_length=4000,
        help_text="Why the details are corrected. Kept with the change in the history.",
    )


class CapaOwnerForm(RevisionForm):
    kept_fetched = ("owner",)

    owner = StaffChoiceField(label="Owner", empty_label="Choose a person")
    reason = reason_field(
        max_length=4000,
    )


class CapaStatusForm(RevisionForm):
    status = forms.ChoiceField(label="New status", widget=forms.RadioSelect)
    reason = reason_field(
        max_length=4000,
    )

    def __init__(self, *args, choices, **kwargs):
        """`choices` are the moves the page offers from the CAPA's status as it reads it. A posted
        form also keeps the status it posted, when a move can reach it, so a status changed by
        someone else meanwhile is reported by the service, with the choice kept, rather than as
        an invalid choice."""
        super().__init__(*args, **kwargs)
        reachable = list(choices)
        posted = self.data.get("status") if self.is_bound else None
        if posted in STATUS_MOVES_TO and posted not in reachable:
            reachable.append(posted)
        self.fields["status"].choices = [(value, STATUS_LABELS[value]) for value in reachable]


class InvestigationForm(RevisionForm):
    extent = _text(
        "Extent",
        rows=4,
        required=False,
        help_text="Which other results, sites, clients or periods may be affected, and what was "
        "checked to find out.",
    )
    risk_level = forms.ChoiceField(
        required=False,
        label="Risk",
        help_text="On the laboratory's own scale (CAPA lists).",
    )
    risk_reasoning = _text(
        "Reasoning for the risk",
        required=False,
        help_text="How likely it is to happen again and how much it would matter.",
    )
    root_cause = _text(
        "Root cause",
        rows=4,
        required=False,
        help_text="Why it happened, or for a preventive action why it could happen.",
    )
    root_cause_method = forms.ChoiceField(
        required=False,
        label="Method",
        help_text="How the root cause was found, from the laboratory's list (CAPA lists).",
    )
    reason = reason_field(
        max_length=4000,
    )

    def __init__(self, *args, levels, methods, current_level="", current_method="", **kwargs):
        """The choices are the laboratory's lists as they stand, with the value the CAPA holds
        added when the list no longer has it (it is kept as recorded)."""
        super().__init__(*args, **kwargs)
        for name, entries, current, empty in (
            ("risk_level", levels, current_level, "Not recorded"),
            ("root_cause_method", methods, current_method, "Not recorded"),
        ):
            values = list(entries)
            if current and current not in values:
                values.append(current)
            self.fields[name].choices = [("", empty), *((value, value) for value in values)]


class CapaActionForm(RevisionForm):
    kept_fetched = ("owner",)

    kind = forms.ChoiceField(
        label="Kind",
        choices=CapaActionKind.choices,
        widget=forms.RadioSelect,
        help_text="A correction fixes what went wrong; a corrective action removes its cause; a "
        "preventive action stops a problem that has not happened.",
    )
    description = _text("Action", max_length=2000, help_text="What is to be done.")
    owner = StaffChoiceField(label="Person", empty_label="Choose a person")
    due_on = forms.DateField(
        label="Due date",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="Today or later.",
    )
    done_when = _text(
        "What will show it is done",
        max_length=1000,
        help_text="The record, result or check that will show the action is complete.",
    )
    reason = reason_field(
        max_length=4000,
    )


class FinishCapaActionForm(RevisionForm):
    note = reason_field(
        label="What was done",
        max_length=2000,
        help_text="What was done and what shows it: the record, result or check, with its "
        "number or reference.",
    )


class VerifyCapaActionForm(SignedRevisionForm):
    history_family = "capa"
    signing_kind = "capa_verification"
    result = forms.ChoiceField(
        label="Result",
        choices=[
            ("verified", "Verified: it was done as planned"),
            ("not_verified", "Not verified: return it to its person"),
        ],
        widget=forms.RadioSelect,
        error_messages={"required": "Choose whether it is verified."},
    )
    note = reason_field(
        label="What was checked, or why it is not verified",
        max_length=2000,
        help_text="Explain this decision. If returning the action, say what is missing.",
    )
    # capa_services.evidence_digest of the evidence the form shows.
    shown_evidence = forms.CharField(widget=forms.HiddenInput, min_length=64, max_length=64)

    def clean(self):
        data = super().clean()
        if data.get("result") == "not_verified" and not data.get("note"):
            self.add_error("note", "Why it is not verified is required.")
        return data


class AskExtensionForm(RevisionForm):
    new_due_on = forms.DateField(
        label="New due date",
        widget=DATE_WIDGET,
        help_text="After its due date, and today or later.",
    )
    reason = reason_field(
        max_length=4000, help_text="Why more time is needed. The supervisor who decides reads it."
    )


class DecideExtensionForm(RevisionForm):
    decision = forms.ChoiceField(
        label="Decision",
        choices=[
            ("granted", "Grant: move its due date to the date asked for"),
            ("refused", "Refuse: keep its due date"),
        ],
        widget=forms.RadioSelect,
        error_messages={"required": "Choose whether to grant it."},
    )
    note = reason_field(help_text="Why the requested extension should be granted or refused.")


class ReasonForm(RevisionForm):
    reason = reason_field(
        max_length=4000,
    )


# ------------------------------------------------------------------------------ evidence


class EvidenceFilesForm(FilesForm):
    """Add files to an action as evidence (capa_services.add_evidence_files): one description for
    the files chosen."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["files"].help_text = (
            "Scans, photos, printouts or exports that show the action was done, such as a signed "
            "training sheet or the revised form."
        )
        self.fields[
            "description"
        ].help_text = (
            "What the files show, such as Training sheet for the revised label check, 12 March."
        )


class EvidenceRecordForm(LinkRecordForm):
    """Link a record in another system to an action as evidence (capa_services.
    link_evidence_record): a nonconformance's linked-record form without what the record is to
    it."""

    role = None


class WithdrawEvidenceForm(WithdrawFileForm):
    pass


class UnlinkForm(ReasonForm):
    """Remove a nonconformance from a CAPA: the page's revisions of both records."""

    nc_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)


class SubmitPlanForm(RevisionForm):
    note = reason_field(max_length=4000)


class LinkNonconformanceForm(RevisionForm):
    number = forms.CharField(
        label="Nonconformance number",
        max_length=40,
        help_text="For example NC-000123. It may be closed.",
        widget=forms.TextInput(attrs=NUMBER_ATTRS),
    )
    reason = reason_field(
        max_length=4000,
    )


class CapaDecisionForm(RevisionForm):
    """A nonconformance's CAPA decision: no CAPA needed, with the reason, or linked to an existing
    CAPA by its number. The revision is the nonconformance's."""

    NOT_NEEDED, LINK = "not_needed", "link"

    decision = forms.ChoiceField(
        label="Decision",
        choices=[(NOT_NEEDED, "No CAPA is needed"), (LINK, "A CAPA is needed: link an open CAPA")],
        widget=forms.RadioSelect,
    )
    number = forms.CharField(
        required=False,
        label="CAPA number",
        max_length=40,
        help_text="For example CAPA-000012. To open a new one, use Start a CAPA instead.",
        widget=forms.TextInput(attrs=NUMBER_ATTRS),
    )
    note = reason_field(help_text="Why no CAPA is needed or why this CAPA applies.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.data.get(self.add_prefix("decision")) == self.NOT_NEEDED:
            self.fields["note"].error_messages["required"] = "Say why no CAPA is needed."

    def clean(self):
        data = super().clean()
        decision = data.get("decision")
        if decision == self.LINK and not (data.get("number") or "").strip():
            self.add_error("number", "Enter the CAPA's number.")
        return data


class PlanCheckForm(RevisionForm):
    """Plan or change the effectiveness check with a reason."""

    check_plan = TextAreaField(
        label="What will be checked",
        max_length=2000,
        help_text="The records, results or measures that will be looked at, over which period, "
        "and what will show the actions worked.",
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    check_from = forms.DateField(
        label="Can be done from",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="The first day the check can be recorded: leave enough time for the actions to "
        "show their effect. A new day is today or later; a day already planned may stay.",
    )
    reason = reason_field(
        max_length=4000,
    )


class EffectivenessForm(RevisionForm):
    result = forms.ChoiceField(
        label="Result", choices=CapaEffectiveness.choices, widget=forms.RadioSelect
    )
    note = reason_field(
        label="What was checked", max_length=4000, help_text="What was checked and what it showed."
    )


class CloseForm(NonconformanceCloseForm):
    """Close the CAPA and sign the closing (capa_services.close), as forms.CloseForm."""

    history_family = "capa"
    signing_kind = "capa_closing"
    note = reason_field(label="Closing note", max_length=4000, help_text="Why the CAPA can close.")


class ApprovePlanForm(SignedRevisionForm):
    history_family = "capa"
    signing_kind = "capa_plan"
    password_help = (
        "An approval cannot be changed or taken back. A later change needs a new approval."
    )
    password_required = "Enter your password to sign this approval."
    reason = reason_field(
        max_length=4000,
    )


class RejectPlanForm(SignedRevisionForm):
    history_family = "capa"
    signing_kind = "capa_plan"
    note = reason_field(max_length=4000)


class SettingsForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    kept_revision = "expected_revision"
    risk_levels = _text(
        "Risk levels",
        rows=5,
        required=False,
        help_text="One per line, lowest first, as your procedure names them. At most 30.",
    )
    root_cause_methods = _text(
        "Root-cause methods",
        rows=6,
        required=False,
        help_text="One per line: the methods your laboratory uses to find a root cause. At most "
        "30.",
    )
    recurrence_watch_days = forms.IntegerField(
        required=False,
        label="Recurrence watch (days)",
        min_value=WATCH_LIMITS[0],
        max_value=WATCH_LIMITS[1],
        help_text="For this many days after a CAPA closes, a new nonconformance with the same area "
        "and source as one linked to it is marked as a possible recurrence. "
        f"{WATCH_LIMITS[0]} to {WATCH_LIMITS[1]}; leave it empty for no watch.",
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
        error_messages={
            "min_value": f"Enter {WATCH_LIMITS[0]} to {WATCH_LIMITS[1]} days, or leave it empty.",
            "max_value": f"Enter {WATCH_LIMITS[0]} to {WATCH_LIMITS[1]} days, or leave it empty.",
            "invalid": "Enter a whole number of days, or leave it empty.",
        },
    )
    reason = reason_field(max_length=4000, required=False)
