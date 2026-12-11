"""Forms of the CAPA pages. They collect and shape input; every rule on a change (who may make it,
required values, dates, the CAPA's state) is checked again in nonconformance.capa_services, whose
refusals the views show on these forms."""

from django import forms
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation
from audit_review.review_forms import NO_PASSWORD, signing_refusal
from core.forms import REASON_HELP, SearchFilter, StaffChoiceField, StyledForm
from documents.forms import NO_PASSWORD_TO_SIGN

from .forms import (
    SHOW_ALL,
    SHOW_CLOSED,
    SHOW_MINE,
    SHOW_OPEN,
    SHOW_OVERDUE,
    FilesForm,
    LinkRecordForm,
    RevisionForm,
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


def _reason(label="Reason", help_text=REASON_HELP, required=True):
    return _text(label, rows=2, help_text=help_text, required=required)


# ------------------------------------------------------------------------------ list filters


class CapaFilter(SearchFilter):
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


class OpenFromNonconformanceForm(RevisionForm):
    """Start a CAPA from a nonconformance; the revision is the nonconformance's."""

    kept_fetched = ("owner",)

    title = forms.CharField(max_length=160)
    problem = _text("Problem statement", rows=5, help_text=PROBLEM_HELP)
    owner = StaffChoiceField(
        required=False,
        label="Owner",
        empty_label="No owner yet",
        help_text="The person who works the CAPA. Leave it empty to choose later.",
    )

    def __init__(self, *args, can_choose_owner=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not can_choose_owner:
            del self.fields["owner"]


class CapaDetailsForm(CapaFields, RevisionForm):
    reason = _reason(
        help_text="Why the details are corrected. Kept with the change in the history."
    )


class CapaOwnerForm(RevisionForm):
    kept_fetched = ("owner",)

    owner = StaffChoiceField(label="Owner", empty_label="Choose a person")
    reason = _reason("Reason (optional)", required=False)


class CapaStatusForm(RevisionForm):
    status = forms.ChoiceField(label="New status", widget=forms.RadioSelect)
    reason = _reason("Reason (optional)", required=False)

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
    reason = _reason()

    def __init__(self, *args, editing=False, approved=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not editing:
            del self.fields["reason"]
        elif not approved:
            self.fields["reason"].required = False
            self.fields["reason"].label = "Reason (optional)"


class FinishCapaActionForm(RevisionForm):
    note = _text(
        "What was done",
        max_length=2000,
        help_text="What was done and what shows it: the record, result or check, with its "
        "number or reference.",
    )


class VerifyCapaActionForm(RevisionForm):
    result = forms.ChoiceField(
        label="Result",
        choices=[
            ("verified", "Verified: it was done as planned"),
            ("not_verified", "Not verified: return it to its person"),
        ],
        widget=forms.RadioSelect,
        error_messages={"required": "Choose whether it is verified."},
    )
    note = _text(
        "What was checked, or why it is not verified",
        max_length=2000,
        required=False,
        help_text="Optional when verified. When not verified, say what is missing: its person "
        "reads it.",
    )
    # capa_services.evidence_digest of the evidence the form shows.
    shown_evidence = forms.CharField(widget=forms.HiddenInput, required=False, max_length=64)


class AskExtensionForm(RevisionForm):
    new_due_on = forms.DateField(
        label="New due date",
        widget=DATE_WIDGET,
        help_text="After its due date, and today or later.",
    )
    reason = _reason(help_text="Why more time is needed. The supervisor who decides reads it.")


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
    note = _text(
        "Note",
        max_length=2000,
        required=False,
        rows=2,
        help_text="Optional when granting. When refusing, give the reason: whoever asked reads it.",
    )


class ReasonForm(RevisionForm):
    reason = _reason()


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
    note = _reason("Note (optional)", required=False, help_text="Kept with the change.")


class LinkNonconformanceForm(RevisionForm):
    number = forms.CharField(
        label="Nonconformance number",
        max_length=40,
        help_text="For example NC-000123. It may be closed.",
        widget=forms.TextInput(attrs=NUMBER_ATTRS),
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
    note = _text(
        "Why no CAPA is needed",
        required=False,
        max_length=2000,
        help_text="Required when no CAPA is needed. For example: a one-off error, corrected, "
        "with no sign of a wider cause.",
    )
    number = forms.CharField(
        required=False,
        label="CAPA number",
        max_length=40,
        help_text="For example CAPA-000012. To open a new one, use Start a CAPA instead.",
        widget=forms.TextInput(attrs=NUMBER_ATTRS),
    )

    def clean(self):
        data = super().clean()
        decision = data.get("decision")
        if decision == self.NOT_NEEDED and not (data.get("note") or "").strip():
            self.add_error("note", "Say why no CAPA is needed.")
        if decision == self.LINK and not (data.get("number") or "").strip():
            self.add_error("number", "Enter the CAPA's number.")
        return data


class PlanCheckForm(RevisionForm):
    """Plan the effectiveness check, or change it (capa_services.plan_check). The reason is asked
    for once the plan has an approved revision."""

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
    reason = TextAreaField(
        label="Reason",
        max_length=4000,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, approved=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not approved:
            del self.fields["reason"]


class EffectivenessForm(RevisionForm):
    result = forms.ChoiceField(
        label="Result", choices=CapaEffectiveness.choices, widget=forms.RadioSelect
    )
    note = _text("What was checked", help_text="What was checked and what it showed.")


class CloseForm(NonconformanceCloseForm):
    """Close the CAPA and sign the closing (capa_services.close), as forms.CloseForm."""

    note = _text("Closing note", help_text="Why the CAPA can close.")


class ApprovePlanForm(StyledForm, forms.Form):
    """Approve the plan and sign it (capa_services.approve_plan). The password is asked for at
    each signing, and checked only once everything else on the form is accepted
    (check_password)."""

    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    # capa_services.facts_digest of what the page shows: what is signed must be exactly that.
    shown_digest = forms.CharField(widget=forms.HiddenInput, min_length=64, max_length=64)

    def __init__(self, *args, request=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.request = request
        field = confirmation.password_field()
        field.help_text = (
            "Signing asks for your password each time. An approval cannot be changed or taken "
            "back; a later change to the plan needs a new approval."
        )
        field.error_messages["required"] = "Enter your password to sign this approval."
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
            refusal = NO_PASSWORD_TO_SIGN
        if refusal:
            self.add_error(name, refusal)
            return False
        self.checked_hash = getattr(self.request, confirmation.CHECKED, None)
        return True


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
