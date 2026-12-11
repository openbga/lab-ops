"""Forms of the internal audit pages. They collect and shape input; every rule on a change (who may
make it, required values, dates, the audit's state) is checked again in internal_audits.services,
whose refusals the views show on these forms."""

from django import forms
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation
from audit_review.review_forms import NO_PASSWORD, signing_refusal
from core.forms import REASON_HELP, SearchFilter, StaffChoiceField, StyledForm
from nonconformance.forms import (
    NO_PATIENT_DATA,
    FilesForm,
    LinkRecordForm,
    RevisionForm,
    TextAreaField,
    WithdrawFileForm,
)
from nonconformance.models import Severity
from teams.models import Team

from .models import Answer, AuditStatus

SHOW_ACTIVE, SHOW_MINE, SHOW_CLOSED, SHOW_ALL = "", "mine", "closed", "any"
SHOW_OPEN, SHOW_OVERDUE, SHOW_MINE_OVERDUE = "", "overdue", "mine-overdue"
NO_PASSWORD_TO_SIGN = (
    "Your account has no password to sign with, so this cannot be signed. Set a password on "
    "Change password first."
)
NO_PATIENT_TEXT = NO_PATIENT_DATA


def _text(label, rows=3, required=True, help_text="", max_length=4000):
    return TextAreaField(
        label=label,
        required=required,
        max_length=max_length,
        help_text=help_text,
        widget=forms.Textarea(attrs={"rows": rows}),
    )


def _reason(label="Reason", help_text=REASON_HELP, required=True):
    return _text(label, rows=2, help_text=help_text, required=required)


class PersonChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, user):
        return user.get_full_name() or user.get_username()


class PeopleChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, user):
        return user.get_full_name() or user.get_username()


class ItemChoiceField(forms.ModelMultipleChoiceField):
    """Items of the audit programme, by programme number, item number and area."""

    def label_from_instance(self, item):
        label = f"{item.programme.number} item {item.number}: {item.area}"
        return f"{label} (removed from the programme)" if item.removed_at else label


# ------------------------------------------------------------------------------ list filters


class AuditFilter(SearchFilter):
    show = forms.ChoiceField(
        required=False,
        label="Show",
        choices=[
            (SHOW_ACTIVE, "Not closed"),
            (SHOW_MINE, "Mine"),
            (SHOW_CLOSED, "Closed"),
            (SHOW_ALL, "All"),
        ],
    )
    status = forms.ChoiceField(required=False, choices=[("", "Any status"), *AuditStatus.choices])


class FindingFilter(SearchFilter):
    show = forms.ChoiceField(
        required=False,
        label="Show",
        choices=[
            (SHOW_OPEN, "Open"),
            (SHOW_OVERDUE, "Response overdue"),
            (SHOW_MINE, "Mine"),
            (SHOW_MINE_OVERDUE, "Mine, response overdue"),
            (SHOW_ALL, "All"),
        ],
    )


# ------------------------------------------------------------------------------ the plan


class PlanFields(StyledForm, forms.Form):
    kept_fetched = ("manager",)

    title = forms.CharField(max_length=160)
    areas = _text(
        "Areas audited",
        rows=2,
        max_length=1000,
        help_text="The sections, sites or activities audited, in the laboratory's own terms.",
    )
    processes = _text(
        "Processes audited",
        rows=2,
        required=False,
        max_length=1000,
        help_text="Such as specimen reception, reporting, or complaint handling.",
    )
    requirements = _text(
        "Requirements and documents audited",
        rows=3,
        required=False,
        max_length=2000,
        help_text="The clauses of a standard, rules, and the laboratory's procedures by number.",
    )
    criteria = _text(
        "Audit criteria",
        rows=3,
        max_length=2000,
        help_text="What the work is compared against: the standard, the rules and the "
        "laboratory's own procedures.",
    )
    planned_from = forms.DateField(
        label="Planned from", widget=forms.DateInput(attrs={"type": "date"})
    )
    planned_to = forms.DateField(label="Planned to", widget=forms.DateInput(attrs={"type": "date"}))
    team = forms.ModelChoiceField(
        label="Team responsible",
        queryset=Team.objects.none(),
        empty_label="Choose a team",
        help_text="The team responsible for what is audited.",
    )
    manager = StaffChoiceField(
        label="Manager",
        empty_label="Choose a person",
        help_text="The manager of what is audited, who acknowledges the report. Not one of the "
        "auditors.",
    )
    lead = PersonChoiceField(
        label="Lead auditor",
        queryset=None,
        empty_label="Choose the lead auditor",
        help_text="Supervisors and holders of Can conduct internal audits.",
    )
    auditors = PeopleChoiceField(
        label="Other auditors",
        queryset=None,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Each auditor states that they do not audit their own work.",
    )
    items = ItemChoiceField(
        label="Programme items",
        queryset=None,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="The items of the audit programme this audit is planned from: approved items "
        "of programmes whose period has not ended, and any the plan names already.",
    )

    # Posted by every plan form that has the Programme items field, so a form of the release before
    # it (still served while this one is deployed) leaves the items as they are instead of taking
    # them off: a form without it says nothing about them (views._plan_data).
    items_offered = forms.BooleanField(required=False, initial=True, widget=forms.HiddenInput)

    def __init__(self, *args, eligible, items, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["team"].queryset = Team.objects.filter(is_active=True).order_by("name")
        self.fields["lead"].queryset = eligible
        self.fields["auditors"].queryset = eligible
        self.fields["items"].queryset = items

    def clean(self):
        data = super().clean()
        start, end = data.get("planned_from"), data.get("planned_to")
        if start and end and end < start:
            self.add_error("planned_to", "Choose the first day or a later one.")
        return data


class AuditCreateForm(PlanFields):
    pass


class PlanForm(PlanFields, RevisionForm):
    reason = _reason(
        "Reason",
        help_text="Why the plan changes. Needed once the audit has started; kept with the "
        "change in the history.",
        required=False,
    )

    def __init__(self, *args, started=False, **kwargs):
        super().__init__(*args, **kwargs)
        if started:
            self.fields["reason"].required = True
            self.fields["reason"].label = "Reason"
        else:
            self.fields["reason"].label = "Reason (optional)"


class ManagerForm(RevisionForm):
    kept_fetched = ("manager",)

    manager = StaffChoiceField(label="Manager", empty_label="Choose a person")
    reason = _reason()


class StatementForm(RevisionForm):
    """An auditor's statement. `in_team`: the auditor belongs to the team responsible as the page
    read it, so the reason is asked for (the service decides again from their memberships)."""

    reason = _reason(
        "Why you audit it all the same",
        help_text="You belong to the team responsible for what is audited. Say why you audit "
        "it, such as no other auditor being available, and how your own work is kept out of it.",
        required=False,
    )

    def __init__(self, *args, in_team=False, **kwargs):
        super().__init__(*args, **kwargs)
        if in_team:
            self.fields["reason"].required = True
        else:
            del self.fields["reason"]


class ConfirmForm(RevisionForm):
    """A step with nothing to type (start the audit)."""


class ReasonForm(RevisionForm):
    reason = _reason()


# ------------------------------------------------------------------------------ the checklist


class QuestionsForm(RevisionForm):
    questions = _text(
        "Questions",
        rows=6,
        max_length=20000,
        help_text="One question for each line. Each is numbered after the checklist's last.",
    )
    reference = forms.CharField(
        label="Requirement or clause (optional)",
        required=False,
        max_length=200,
        help_text="Given to every question added here, such as a clause or a procedure number.",
    )


class QuestionForm(RevisionForm):
    text = _text("Question", rows=3, max_length=1000)
    reference = forms.CharField(
        label="Requirement or clause (optional)", required=False, max_length=200
    )


class AnswerForm(RevisionForm):
    answer = forms.ChoiceField(label="Answer", choices=Answer.choices, widget=forms.RadioSelect)
    note = _text(
        "Note",
        rows=3,
        required=False,
        max_length=2000,
        help_text="What was examined and found. Needed for every answer but Conforming.",
    )


# ------------------------------------------------------------------------------ findings


RECORDED_ACTION = "As recorded on this finding: needs corrective action"
RECORDED_NO_ACTION = "As recorded on this finding: needs no corrective action"


def recorded_label(name, needs_action):
    """The label of a finding's own class offered as recorded: the name with the rule it keeps,
    so the option is told apart from the same name on the list by its own text (an enhanced
    picker and a screen reader do not always announce the group)."""
    rule = "needs corrective action" if needs_action else "needs no corrective action"
    return f"{name} (as recorded: {rule})"


class ClassChoiceField(forms.ChoiceField):
    """The class chosen, as services.class_choice writes it. A value offered when the form was
    drawn may name a class the list has moved or dropped since: it is passed on, and the service
    says what changed, rather than refused here as not one of the choices."""

    def valid_value(self, value):
        return super().valid_value(value) or str(value)[:2] in ("0:", "1:")


class FindingForm(RevisionForm):
    statement = _text("What was found", rows=3, max_length=1000)
    finding_class = ClassChoiceField(label="Class")
    requirement = _text(
        "Requirement",
        rows=2,
        max_length=1000,
        help_text="The requirement it does not meet, or that it concerns, with its clause or "
        "procedure number.",
    )
    evidence = _text(
        "Evidence",
        rows=4,
        help_text="What was seen, read or heard, with the records' numbers.",
    )
    respond_by = forms.DateField(
        label="Response due",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text="Needed for a class that needs corrective action.",
    )
    question = forms.TypedChoiceField(
        label="Checklist question (optional)", required=False, coerce=int, empty_value=None
    )

    def __init__(self, *args, classes, questions, current=None, **kwargs):
        """`classes`: [(class, needs action)] on the laboratory's list now, offered in its order.
        `current`: (class, needs action) a finding holds already. When the list no longer holds
        it with that rule (taken off, or moved to the other list), it is offered first, in a group
        of its own naming the rule it keeps. Each value names the rule it was offered with
        (services.class_choice)."""
        super().__init__(*args, **kwargs)
        from .services import class_choice

        groups = {True: [], False: []}
        for name, action in classes:
            groups[action].append((class_choice(name, action), name))
        choices = [("", "Choose a class")]
        if current is not None and current not in classes:
            name, action = current
            heading = RECORDED_ACTION if action else RECORDED_NO_ACTION
            choices.append((heading, [(class_choice(name, action), recorded_label(name, action))]))
        if groups[True]:
            choices.append(("Needs corrective action", groups[True]))
        if groups[False]:
            choices.append(("Needs no corrective action", groups[False]))
        self.fields["finding_class"].choices = choices
        self.fields["question"].choices = [("", "None")] + [
            (question.pk, f"{question.number}. {question.text[:80]}") for question in questions
        ]


class LinkForm(RevisionForm):
    number = forms.CharField(
        label="Nonconformance or CAPA number",
        max_length=20,
        help_text="Such as NC-000123 or CAPA-000045.",
    )


class OpenNonconformanceForm(RevisionForm):
    kept_fetched = ("owner",)

    title = forms.CharField(max_length=160)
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


class OpenCapaForm(RevisionForm):
    kept_fetched = ("owner",)

    title = forms.CharField(max_length=160)
    problem = _text(
        "Problem statement",
        rows=5,
        help_text="What the problem is: what, where, since when and how it was found.",
    )
    owner = StaffChoiceField(
        required=False,
        label="Owner",
        empty_label="No owner yet",
        help_text="The person who works the CAPA. Leave it empty to choose later.",
    )


class CloseFindingForm(RevisionForm):
    note = _text(
        "What was carried out and how it was checked",
        rows=4,
        help_text="The correction and corrective action carried out, and how you checked that "
        "they were done and work.",
    )


class ClassesForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    kept_revision = "expected_revision"

    action_classes = _text(
        "Classes that need corrective action",
        rows=4,
        required=False,
        max_length=2000,
        help_text="One for each line, such as Major nonconformity. A finding of one of these "
        "classes is closed only with a nonconformance or a CAPA linked.",
    )
    other_classes = _text(
        "Classes that need none",
        rows=4,
        required=False,
        max_length=2000,
        help_text="One for each line, such as Observation or Opportunity for improvement.",
    )


# ------------------------------------------------------------------------------ signing


class SignForm(RevisionForm):
    """Sign the report (with its summary) or acknowledge it. The page shows what is signed and
    carries a checksum of it (`shown_digest`, nonconformance.signing.facts_digest). The password
    is asked for at each signing, and checked only once everything else on the form is accepted
    (check_password). What a session limit keeps of it is the summary, never the password."""

    shown_digest = forms.CharField(widget=forms.HiddenInput, min_length=64, max_length=64)

    def __init__(self, *args, request=None, with_summary=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.request = request
        if with_summary:
            # Named "note", as the closing pages' text is (nonconformance.views._closing_response
            # draws it again after a refusal).
            self.fields["note"] = _text(
                "Summary and conclusions",
                rows=5,
                help_text="What the audit found overall, and its conclusion about the work "
                "audited.",
            )
        field = confirmation.password_field()
        field.help_text = (
            "Signing asks for your password each time. A signature cannot be changed or taken back."
        )
        field.error_messages["required"] = "Enter your password to sign."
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


# ------------------------------------------------------------------------------ what was examined

EXAMINED_KINDS = {
    "ticket": "Ticket",
    "quality": "Nonconformance or CAPA",
    "document": "Controlled document",
}
EXAMINED_NOTE_HELP = (
    "Optional: what was looked at, such as The chain of custody and the report date. Do not enter "
    "patient names or identifiers."
)


def _note():
    return _text(
        "Note (optional)", rows=2, required=False, max_length=1000, help_text=EXAMINED_NOTE_HELP
    )


class ExaminedForm(RevisionForm):
    """List something examined by its number (services.add_examined). `kinds` are the kinds
    offered: a ticket always, a nonconformance or CAPA and a controlled document while their
    modules are on."""

    kind = forms.ChoiceField(label="What was examined", widget=forms.RadioSelect)
    number = forms.CharField(
        label="Number",
        max_length=60,
        help_text="A ticket's number such as REQ-000123, a nonconformance's or CAPA's such as "
        "NC-000123 or CAPA-000045, or the document's own number such as SOP-CHEM-012.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    note = _note()

    def __init__(self, *args, kinds=tuple(EXAMINED_KINDS), **kwargs):
        super().__init__(*args, **kwargs)
        # Never chosen in advance, even when one kind is offered: a number typed for a kind no
        # longer offered (a draft given back after its module was switched off) is not saved as
        # another kind's without the auditor choosing it.
        self.fields["kind"].choices = [(kind, EXAMINED_KINDS[kind]) for kind in kinds]


class ExaminedRecordForm(LinkRecordForm):
    """List a record in another system as examined (services.link_examined_record): a
    nonconformance's linked-record form without what the record is to it, with a note."""

    role = None
    note = _note()


class AuditFilesForm(FilesForm):
    """Add files to what was examined (services.add_files): one description for the files
    chosen."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["files"].help_text = (
            "Photos, scans, printouts or exports of what was examined, such as a page of a "
            "logbook or a completed form."
        )
        self.fields[
            "description"
        ].help_text = "What the files show, such as Balance log for March, pages 4 to 6."


class WithdrawAuditFileForm(WithdrawFileForm):
    # A line break counts once, as on the audit's other text areas.
    reason = _reason(
        help_text="Kept with the file, which stays listed as Withdrawn. Only a supervisor can "
        "still download it."
    )
