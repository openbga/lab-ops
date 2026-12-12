"""Forms of the staff request pages. Validation of the rules themselves is in desk.services; these
forms collect and shape input. The team and the person are one choice ("Assign to", grouped by
team), so a person is only ever offered with a team they belong to."""

from urllib.parse import urlencode

from django import forms
from django.db.models import OuterRef, Q
from django.urls import reverse_lazy

from accounts.confirmation import ConfirmIdentity
from accounts.models import User
from attachments.forms import AttachmentsField
from clients.models import Client, ClientContact, ClientSite
from core.countries import COUNTRIES
from core.forms import REASON_HELP, GroupedForm, StyledForm
from core.ids import whole_number
from core.lab_profile_forms import GroupedForm as LabGroupedForm
from core.lookups import RemoteSelect, staff_label
from locations.models import locations_enabled
from region_access.clients import staff_clients
from region_access.scope import ticket_recipients
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory
from taxonomy.services import allows_privacy_intake, offered_categories
from teams.models import Team, TeamMembership
from work_time.forms import TimeFields

from .lookups import MENTION_LOOKUP, MentionSelect
from .models import (
    Channel,
    ComplaintDecision,
    ContactChannel,
    ContactDirection,
    ContactOutcome,
    EmergencyReason,
    EntryKind,
    Status,
    ViewSharing,
)
from .permissions import may_transfer

STAFF_CHANNELS = [choice for choice in Channel.choices if choice[0] != Channel.PORTAL]


def ticket_revision(request, ticket):
    """Use the version shown in the pane when opening an action over it. On a refused
    save, keep the posted revision. Anything malformed or in the future is stale."""
    if request.method == "POST":
        raw = request.POST.get("expected_revision")
    elif "X-VR-Ticket-Revision" in request.headers:
        raw = request.headers["X-VR-Ticket-Revision"]
    else:
        return ticket.revision
    seen = whole_number(raw) or 0
    return seen if seen <= ticket.revision else 0


def person_name(user):
    return user.get_full_name() or user.get_username()


def assign_choices(
    empty_label=None,
    *,
    locations=False,
    ticket=None,
    within=False,
    same_team=False,
    eligible_users=None,
):
    """Grouped choices "<team id>:" (the team, nobody yet) and "<team id>:<user id>"."""
    from accounts.roles import ROLES
    from jobs.actor import system_account_ids

    # The teams first, then their members: a team switched on or off between the two readings is
    # either listed with its members or not at all, never alone.
    teams = Team.objects.filter(is_active=True)
    if locations:
        teams = teams.select_related("laboratory")
    if same_team:
        teams = teams.filter(pk=ticket.team_id)
    elif within:
        teams = teams.filter(Q(laboratory_id=ticket.laboratory_id) | Q(pk=ticket.team_id))
    teams = list(teams)
    eligible = Q()
    if ticket and any(
        t.pk == ticket.team_id and t.laboratory_id != ticket.laboratory_id for t in teams
    ):
        eligible = ~Q(team_id=ticket.team_id) | Q(
            user__in=User.objects.filter(ticket_recipients(ticket))
        )
    if ticket and ticket.category.preset == "privacy":
        from .selectors import patient_grant

        eligible &= patient_grant(OuterRef("user_id"))
    if eligible_users is not None:
        eligible &= Q(user__in=eligible_users)
    members = {}
    for membership in (
        TeamMembership.objects.filter(
            eligible,
            team_id__in=[team.pk for team in teams],
            user__is_active=True,
            user__client__isnull=True,
            # Only staff who can open the team's tickets: a member without a role cannot.
            user__groups__name__in=ROLES,
        )
        .exclude(user_id__in=system_account_ids())
        .select_related("user")
        .distinct()
    ):
        members.setdefault(membership.team_id, []).append(membership.user)
    choices = [("", empty_label)] if empty_label else []
    for team in teams:
        people = sorted(members.get(team.pk, []), key=lambda u: person_name(u).lower())
        label = f"{team.name} · {team.laboratory.name}" if locations else team.name
        group = [(f"{team.pk}:", f"{label} (nobody yet)")]
        # The team in the label too: a person in two teams must be told apart once chosen.
        group += [(f"{team.pk}:{user.pk}", f"{person_name(user)} ({label})") for user in people]
        choices.append((label, group))
    return choices


def parse_assignment(value):
    """(team, assignee or None) from an "Assign to" value; ValidationError if unknown."""
    try:
        team_id, _, user_id = value.partition(":")
        team = Team.objects.get(pk=int(team_id))
        assignee = User.objects.get(pk=int(user_id)) if user_id else None
    except ValueError, Team.DoesNotExist, User.DoesNotExist:
        raise forms.ValidationError("Choose a team or a person.") from None
    return team, assignee


def category_choices(user=None):
    """Categories a staff request may take (taxonomy.services.offered_categories), under their
    groups."""
    groups = {}
    for category in offered_categories(user=user):
        groups.setdefault(category.parent.name, []).append((category.pk, category.name))
    return [("", "Choose a category"), *groups.items()]


class CategoryField(forms.TypedChoiceField):
    """An active category (not a group), offered under its group."""

    def __init__(self, **kwargs):
        kwargs.setdefault("label", "Category")
        super().__init__(coerce=self._category, **kwargs)
        self.choices = category_choices

    @staticmethod
    def _category(value):
        try:
            return RequestCategory.objects.get(pk=int(value), parent__isnull=False)
        except ValueError, RequestCategory.DoesNotExist:
            raise forms.ValidationError("Choose a category.") from None

    def valid_value(self, value):
        return True  # the coercion checks it against the database


def guidance_attrs(*, category=False):
    """Refresh the section from its selectors alone. Answers must stay out of the URL."""
    attrs = {
        "data-vr-ticket-choice": "",
        "hx-get": reverse_lazy("desk:category-guidance"),
        "hx-trigger": "change",
        "hx-target": "#category-section",
        "hx-swap": "innerHTML",
        "hx-sync": "#category-section:replace",
        "hx-include": "[data-vr-ticket-choice]",
    }
    if category:
        # A new category starts with a fresh choice, including its sole form if it has one.
        attrs["hx-params"] = "not request_form"
    return attrs


class RequestCreateForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("What it is about", (("category", "col-md-8"), ("priority", "col-md-4"))),
        (
            "Who it is from",
            (
                ("client", "col-md-6"),
                ("site", "col-md-6"),
                ("contact", "col-md-6"),
                ("reported_by", "col-md-6"),
                ("channel", "col-md-6"),
                ("client_reference", "col-md-6"),
                ("country", "col-md-6"),
            ),
        ),
        (
            "The ticket",
            (
                ("subject", "col-12"),
                ("first_entry_kind", "col-12"),
                ("body", "col-12"),
                ("files", "col-12"),
            ),
        ),
        ("Routing", (("assign_to", "col-12"),)),
    )
    # Lists fetched as one types whose chosen record is kept across a sign-out by a session limit
    # (accounts.kept), and given back only while the field still offers it.
    kept_fetched = ("client", "site", "contact")

    category = CategoryField()
    priority = forms.ChoiceField(
        required=False,
        choices=[("", "The category's priority"), *Priority.choices],
    )
    client = forms.ModelChoiceField(
        required=False,
        queryset=Client.objects.filter(is_active=True),
        widget=RemoteSelect("active-clients"),
        label="Organization",
        empty_label="No organization",
        help_text="Choose an organization to see its ticket forms. Leave empty for an anonymous "
        "caller or an internal issue.",
    )
    site = forms.ModelChoiceField(
        required=False,
        queryset=ClientSite.objects.filter(is_active=True).select_related("client"),
        widget=RemoteSelect("desk-sites"),
        help_text="Search by site or organization name. Choosing it fills in the organization.",
    )
    country = forms.ChoiceField(
        required=False,
        choices=[("", "No country supplied"), *COUNTRIES],
        help_text="Choose a country only if the site and organization have none recorded.",
    )
    contact = forms.ModelChoiceField(
        required=False,
        queryset=ClientContact.objects.filter(is_active=True).select_related("client"),
        widget=RemoteSelect("desk-contacts"),
        help_text="The person who raised it. Choosing them fills in the organization.",
    )
    reported_by = forms.CharField(
        required=False,
        max_length=160,
        label="Reported by",
        help_text="An unknown caller's name and role, when there is no contact.",
    )
    channel = forms.ChoiceField(choices=STAFF_CHANNELS, initial=Channel.PHONE)
    client_reference = forms.CharField(
        required=False,
        max_length=80,
        label="Reference given",
        help_text="An order, accession, sample, report or invoice number the caller gave.",
    )
    subject = forms.CharField(max_length=120)
    first_entry_kind = forms.ChoiceField(
        label="The first entry is",
        choices=[
            (EntryKind.NOTE, "An internal note (staff only)"),
            (EntryKind.REPLY, "A reply the client sees in the portal"),
        ],
        initial=EntryKind.NOTE,
        widget=forms.RadioSelect,
    )
    body = forms.CharField(
        label="What the client asked",
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text="Use an order, accession or sample number; never a patient's name or date of "
        "birth.",
    )
    files = AttachmentsField(audience="staff")
    assign_to = forms.ChoiceField(
        required=False,
        label="Assign to",
        help_text="Empty: the category's team, or the default team.",
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["category"].choices = lambda: category_choices(user)
        clients = staff_clients(user) if user is not None else Client.objects.none()
        self.fields["client"].queryset = clients.filter(is_active=True)
        for name in ("site", "contact"):
            field = self.fields[name]
            field.queryset = field.queryset.filter(client__in=self.fields["client"].queryset)
        if locations_enabled():
            del self.fields["assign_to"]
        else:
            del self.fields["country"]
            self.fields["assign_to"].choices = assign_choices("The category's team")
        for name in ("category", *self.kept_fetched):
            self.fields[name].widget.attrs.update(guidance_attrs(category=name == "category"))

    def clean_category(self):
        category = self.cleaned_data["category"]
        if category.preset == "privacy" and not allows_privacy_intake(self.user):
            raise forms.ValidationError("Choose an available category.")
        return category

    def clean(self):
        data = super().clean()
        client = data.get("client")
        for name in ("site", "contact"):
            record = data.get(name)
            if record is None:
                continue
            if client is None:
                client = data["client"] = record.client
            elif record.client_id != client.pk:
                self.add_error(name, "Choose one of the organization's own.")
        if "assign_to" not in self.fields and self.data.get("assign_to"):
            self.add_error(
                None, "Teams are now assigned automatically. Review the ticket and try again."
            )
        if data.get("assign_to"):
            try:
                data["team"], data["assignee"] = parse_assignment(data["assign_to"])
            except forms.ValidationError as exc:
                self.add_error("assign_to", exc)
        return data


class RevisionForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)


class MentionField(forms.ModelMultipleChoiceField):
    label_from_instance = staticmethod(staff_label)


class EntryForm(RevisionForm, TimeFields):
    """A reply, an internal note or a logged contact, with optional time and status."""

    kind = forms.ChoiceField(
        choices=[
            (EntryKind.REPLY, "Reply"),
            (EntryKind.NOTE, "Note"),
            (EntryKind.CONTACT, "Log contact"),
        ],
        widget=forms.RadioSelect,
    )
    body = forms.CharField(label="Message", widget=forms.Textarea(attrs={"rows": 4}))
    handover = forms.BooleanField(
        label="Flag for shift handover",
        required=False,
        help_text="Write the next step. The ticket appears in its team's handover queue.",
    )
    mentions = MentionField(
        queryset=User.objects.none(),
        required=False,
        label="Mention colleagues",
        help_text="Choose colleagues to notify about this internal note.",
        widget=MentionSelect(MENTION_LOOKUP),
        error_messages={
            "invalid_choice": "Some selected colleagues can no longer be mentioned. "
            "Check your selection.",
            "invalid_pk_value": "Choose colleagues from the list.",
        },
    )
    contact_direction = forms.ChoiceField(
        required=False, choices=[("", "Choose")] + ContactDirection.choices, label="Direction"
    )
    contact_channel = forms.ChoiceField(
        required=False, choices=[("", "Choose")] + ContactChannel.choices, label="By"
    )
    contact_with = forms.CharField(required=False, max_length=160, label="With whom")
    contact_outcome = forms.ChoiceField(
        required=False, choices=[("", "Choose")] + ContactOutcome.choices, label="Outcome"
    )
    files = AttachmentsField(audience="staff")
    new_status = forms.ChoiceField(
        required=False,
        label="Then set status",
        choices=[
            ("", "Keep the status"),
            (Status.OPEN, Status.OPEN.label),
            (Status.WAITING_CLIENT, Status.WAITING_CLIENT.label),
            (Status.WAITING_THIRD_PARTY, Status.WAITING_THIRD_PARTY.label),
        ],
    )

    def __init__(self, *args, actor, ticket, closed=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["minutes"].required = False
        self.fields["worked_on"].required = False
        self.fields["worked_on"].help_text = "Leave blank for today at the performing laboratory."
        if closed:
            self.offer_note_only()
        self.refresh_mentions(actor, ticket)

    def refresh_mentions(self, actor, ticket):
        """On a retry, render only selections that the current reader can still mention."""
        from .following import mention_recipients

        field = self.fields["mentions"]
        field.widget.scope = "?" + urlencode({"viewer": actor.pk, "ticket": ticket.pk})
        if self.is_bound and self["kind"].value() == EntryKind.NOTE and self["mentions"].data:
            field.queryset = mention_recipients(actor, ticket)

    def offer_note_only(self):
        """A closed ticket takes internal notes only: the composer offers nothing else."""
        self.fields["kind"].choices = [(EntryKind.NOTE, "Note")]

    def clean(self):
        data = super().clean()
        if data.get("kind") != EntryKind.NOTE:
            data["handover"] = False
        if self["kind"].value() != EntryKind.NOTE and self["mentions"].data:
            self.errors.pop("mentions", None)  # The picker is hidden outside Note.
            self.add_error(None, "Choose Note to mention colleagues.")
        if (
            "minutes" in data
            and data["minutes"] is None
            and (data.get("worked_on") or data.get("work_note"))
        ):
            self.add_error("minutes", "Enter the time worked in whole minutes.")
        if data.get("files") and data.get("kind") == EntryKind.CONTACT:
            self.add_error(
                "files",
                "Files go with a reply or a note, not a logged contact. Choose the files again.",
            )
        return data

    def clean_mentions(self):
        return tuple(user.pk for user in self.cleaned_data["mentions"])

    def work_time(self):
        if self.cleaned_data["minutes"] is None:
            return None
        return {name: self.cleaned_data[name] for name in ("minutes", "worked_on", "work_note")}

    def contact(self):
        data = self.cleaned_data
        if data["kind"] != EntryKind.CONTACT:
            return None
        return {
            "direction": data["contact_direction"],
            "channel": data["contact_channel"],
            "with_whom": data["contact_with"],
            "outcome": data["contact_outcome"],
        }


class AssignForm(RevisionForm):
    assign_to = forms.ChoiceField(label="Assign to")
    reason = forms.CharField(
        required=False,
        label="Reason (optional)",
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, actor, ticket, placement, **kwargs):
        super().__init__(*args, **kwargs)
        locations = locations_enabled()
        within = locations and not may_transfer(actor, ticket)
        self.fields["assign_to"].choices = assign_choices(
            locations=locations, ticket=ticket, within=within, same_team=within and placement
        )
        if within and placement:
            self.fields[
                "assign_to"
            ].help_text = "Only a supervisor or current team lead can make a placement exception."
        elif within:
            self.fields[
                "assign_to"
            ].help_text = (
                "Only a supervisor or current team lead can transfer work between laboratories."
            )
        elif locations:
            self.fields["reason"].label = "Reason"
            move = "team" if placement else "laboratory"
            self.fields["reason"].help_text = (
                f"Required for a move to another {move}. " + REASON_HELP
            )

    def clean_assign_to(self):
        return parse_assignment(self.cleaned_data["assign_to"])


def status_choices(current):
    """The statuses a request in `current` may move to."""
    if current == Status.CLOSED:
        return []
    if current == Status.RESOLVED:
        return [
            (Status.CLOSED, "Closed"),
            (Status.OPEN, "Open (reopen)"),
            (Status.WAITING_CLIENT, "Waiting on client (reopen)"),
            (Status.WAITING_THIRD_PARTY, "Waiting on third party (reopen)"),
        ]
    return [(value, label) for value, label in Status.choices if value not in (current, "closed")]


class StatusForm(RevisionForm):
    status = forms.ChoiceField(label="New status", widget=forms.RadioSelect)
    summary = forms.CharField(
        required=False,
        label="Resolution summary",
        help_text="Required to resolve: what was done. Internal; the client does not see it.",
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    reason = forms.CharField(
        required=False,
        label="Reason",
        help_text="Required to reopen a resolved ticket. " + REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, current, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["status"].choices = status_choices(current)


class PropertiesForm(RevisionForm):
    original_problem_reason = forms.CharField(required=False, widget=forms.HiddenInput)
    category = CategoryField()
    priority = forms.ChoiceField(choices=Priority.choices)
    reason = forms.CharField(
        required=False,
        label="Reason (optional)",
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, category, **kwargs):
        super().__init__(*args, **kwargs)
        if category.preset == "privacy":
            field = self.fields["category"]
            field.choices = [(category.pk, category.name)]
            field.disabled = True
            field.help_text = "Privacy tickets stay in their original category."
        elif self.initial.get("original_problem_reason") not in (None, "none"):
            field = self.fields["reason"]
            field.label = "Reason"
            field.help_text = "Required when changing the category. " + REASON_HELP


class CountryCorrectionForm(RevisionForm):
    country = forms.ChoiceField(
        required=False,
        choices=[("", "No country recorded"), *COUNTRIES],
        help_text="The region is recalculated. The team and performing laboratory stay the same.",
    )
    reason = forms.CharField(help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 3}))


class ReasonForm(RevisionForm):
    reason = forms.CharField(
        label="Reason", help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2})
    )


class WithdrawForm(RevisionForm):
    reason = forms.CharField(
        label="Why withdraw this reply",
        help_text="The client no longer sees the reply; staff still do, with this reason.",
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class ComplaintDecisionForm(RevisionForm):
    decision = forms.ChoiceField(
        choices=ComplaintDecision.choices, widget=forms.RadioSelect, label="Decision"
    )
    rationale = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}))


class ComplaintRecordForm(RevisionForm):
    findings = forms.CharField(
        required=False, label="Findings and actions", widget=forms.Textarea(attrs={"rows": 4})
    )
    corrective_action_reference = forms.CharField(
        required=False,
        max_length=120,
        label="Corrective action reference",
        help_text="Its number in the laboratory's quality system.",
    )
    outcome_communicated_on = forms.DateField(
        required=False,
        label="Outcome communicated on",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    outcome_communicated_how = forms.CharField(
        required=False, max_length=120, label="How it was communicated"
    )


class ComplaintReviewForm(RevisionForm):
    note = forms.CharField(
        label="Review note",
        help_text="What you checked and your conclusion.",
        widget=forms.Textarea(attrs={"rows": 3}),
    )


BULK_ACTIONS = [("assign", "Assign"), ("status", "Set status"), ("close", "Close")]


def _choice_values(choices):
    """The values of grouped or flat choices."""
    values = set()
    for value, label in choices:
        if isinstance(label, (list, tuple)):
            values.update(inner for inner, _label in label)
        else:
            values.add(value)
    return values


# A refused value is not repeated back: it is whatever was posted.
NOT_OFFERED = {"invalid_choice": "Choose one of the options offered."}


class BulkForm(StyledForm, forms.Form):
    reason = forms.CharField(required=False, label="Transfer reason")
    action = forms.ChoiceField(
        choices=BULK_ACTIONS, label="With the selected", error_messages=NOT_OFFERED
    )
    assign_to = forms.ChoiceField(required=False, label="Assign to", error_messages=NOT_OFFERED)
    status = forms.ChoiceField(
        required=False,
        label="Status",
        error_messages=NOT_OFFERED,
        choices=[
            ("", "Choose"),
            (Status.OPEN, Status.OPEN.label),
            (Status.WAITING_CLIENT, Status.WAITING_CLIENT.label),
            (Status.WAITING_THIRD_PARTY, Status.WAITING_THIRD_PARTY.label),
        ],
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.locations = locations_enabled()
        if not self.locations:
            del self.fields["reason"]
        self.fields["assign_to"].choices = assign_choices("Choose", locations=self.locations)

    def refresh_choices(self):
        """Read the teams and their members now: a refused form drawn again offers them as they
        stand after the change it posted. Only the posted choice is judged again: kept when it
        is still offered (said so when it was refused as not offered and is offered again), and
        cleared, with the reason, when it is no longer offered; the other errors stay."""
        field = self.fields["assign_to"]
        field.choices = assign_choices("Choose", locations=self.locations)
        chosen = self.data.get("assign_to", "") if self.is_bound else ""
        if not chosen:
            return
        offered = chosen in _choice_values(field.choices)
        refused = [error.code for error in self.errors.as_data().get("assign_to", [])]
        if offered and "invalid_choice" in refused:
            self.errors["assign_to"] = self.error_class(
                [
                    "The teams changed while you were choosing, and this choice is offered again. "
                    "Check it and apply again."
                ]
            )
        elif not offered:
            self.data = self.data.copy()
            self.data["assign_to"] = ""
            if "invalid_choice" not in refused:
                self.errors.setdefault("assign_to", self.error_class()).append(
                    "The teams changed while you were choosing, and this choice is no longer "
                    "offered. Choose a team or a person again."
                )

    def clean(self):
        data = super().clean()
        if data.get("action") == "assign":
            if not data.get("assign_to"):
                self.add_error("assign_to", "Choose a team or a person.")
            else:
                try:
                    data["team"], data["assignee"] = parse_assignment(data["assign_to"])
                except forms.ValidationError as exc:
                    self.add_error("assign_to", exc)
        if data.get("action") == "status" and not data.get("status"):
            self.add_error("status", "Choose a status.")
        return data


class SavedViewForm(StyledForm, forms.Form):
    name = forms.CharField(max_length=80, label="View name")
    shared_with = forms.ChoiceField(
        choices=ViewSharing.choices, initial=ViewSharing.PRIVATE, label="Who sees it"
    )
    team = forms.ModelChoiceField(
        required=False,
        queryset=Team.objects.filter(is_active=True),
        empty_label="Choose a team",
        help_text="For a view shared with a team.",
    )


class EmergencyAccessForm(ConfirmIdentity, LabGroupedForm, forms.Form):
    """Start emergency access to the patient information on one ticket (desk.emergency.start):
    why, as a code and in the person's own words, and Confirm it is you (accounts.confirmation)."""

    reason = forms.ChoiceField(
        label="Why you need it",
        choices=EmergencyReason.choices,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
        error_messages={"required": "Choose why you need it."},
    )
    explanation = forms.CharField(
        label="What the emergency is",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3, "class": "form-control"}),
        help_text=(
            "Say who needs the information and why it cannot wait, for example the caller and "
            "what they asked. Leave out patient information: no names, identifiers or dates of "
            "birth. Reviewers read it."
        ),
        error_messages={"required": "Say why you need it, without patient information."},
    )
    groups = (("Your reason", ["reason", "explanation"]),)
