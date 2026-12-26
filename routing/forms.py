"""Administrator forms for ticket rules and a read-only trial of the active list."""

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from core.forms import REASON_HELP
from core.lookups import RemoteSelectMultiple, role_holders, staff_label
from desk.models import Status
from locations.models import region_for_country
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory
from teams.models import Team

from .condition_sample import ConditionSample, check_sample_lists, sample_field
from .conditions import test_fields
from .editor import attach_conditions, condition_post, read_conditions, ticket_field_choices
from .facts import sample_facts
from .fields import assignee_field, event_catalog
from .models import Event, Rule
from .pickers import value_codes
from .services import routing_tables
from .trigger_forms import attach_triggers, read_triggers
from .triggers import subscribed

RECIPIENTS = {
    "assignee": "Assignee",
    "members": "Team members",
    "leads": "Team leads",
    "owner": "Organization’s account owner",
}
TARGETS = {"response": "First response", "resolution": "Resolution"}
STATES = {"unassigned": "Unassigned", **{s.value: s.label for s in Status if s != Status.CLOSED}}


def event_choice():
    return forms.ChoiceField(
        label="Event",
        choices=Event.choices,
        initial=Event.CREATED,
        widget=forms.Select(attrs={"data-rule-refresh": ""}),
    )


class ReasonForm(forms.Form):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = forms.CharField(max_length=1000, widget=forms.Textarea, help_text=REASON_HELP)


class MoveForm(ReasonForm):
    expected_order = forms.CharField(widget=forms.HiddenInput)
    position = forms.TypedChoiceField(label="New position", coerce=int)

    def __init__(self, *args, rules, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["position"].choices = [
            (rule.position, f"{rule.position} · {rule.current.name}") for rule in rules
        ]


def _initial(revision):
    if not revision:
        return {}
    staff = [entry.split(":")[1] for entry in revision.notify if entry.startswith("staff:")]
    return {
        "name": revision.name,
        "team": revision.team_id,
        "priority": revision.priority,
        "table": revision.table_id,
        "note": revision.note,
        "notify": [key for key in revision.notify if key in RECIPIENTS],
        "staff": staff,
        "stop": revision.stop,
        "expected_revision": revision.number,
    }


def _redisplay(form, post):
    """Carry unsaved input through a row or event change, without validating a partial draft."""
    for name, field in form.fields.items():
        form.initial[name] = field.widget.value_from_datadict(post, {}, name)


class EventForm(forms.Form):
    event = event_choice()
    target = forms.ChoiceField(label="Service target", choices=TARGETS)
    state = forms.ChoiceField(label="State", choices=STATES)
    minutes = forms.IntegerField(
        label="Time in state",
        min_value=1,
        max_value=525600,
        widget=forms.NumberInput(attrs={"unit": _("minutes")}),
    )
    business = forms.BooleanField(
        label="Count business hours only",
        required=False,
        help_text="Uses the service calendar. A target without a calendar counts all hours. "
        "Tickets without a target do not qualify for business time.",
    )

    def configure_event(self, actor):
        event = self["event"].value() or Event.CREATED
        self.changes = event != Event.CREATED
        if event != Event.TARGET:
            self.fields.pop("target")
        if event != Event.ELAPSED:
            for name in ("state", "minutes", "business"):
                self.fields.pop(name)
        self.catalog = event_catalog(actor, {event})
        self.locations = "country" in self.catalog

    def timer(self):
        return {
            key: self.cleaned_data[key]
            for key in ("target", "state", "minutes", "business")
            if key in self.cleaned_data
        }


DIRECT_ACTIONS = ("team", "priority")
ACTIONS = (*DIRECT_ACTIONS, "table", "note", "notify", "staff")
EMAIL_HELP = _(
    "Only people who can open the ticket receive its number by email. No ticket text is sent."
)


class ActionRowsInput(forms.HiddenInput):
    """Keep the action names in one field so large rules still fit without scripts."""

    def format_value(self, value):
        return " ".join(value or ())

    def value_from_datadict(self, data, files, name):
        rows = data.getlist(name)
        # Older open forms send one field per action.
        return rows[0].split(maxsplit=len(ACTIONS)) if len(rows) == 1 else rows


class RecipientSelect(RemoteSelectMultiple):
    """Keep a shortened recipient list from being saved without review."""

    unavailable_label = _("Unavailable recipients")

    def optgroups(self, name, value, attrs=None):
        groups = super().optgroups(name, value, attrs)
        options = groups[0][1]
        if len(options) < len(set(value)):
            # Never echo missing account IDs. The field rejects this nonnumeric
            # selection until the editor removes it or the entire action.
            options.append(
                self.create_option(name, "unavailable", self.unavailable_label, True, len(options))
            )
        return groups


class RuleForm(ReasonForm):
    condition_view = forms.CharField(
        required=False, widget=forms.HiddenInput(attrs={"disabled": True})
    )
    sample_open = forms.CharField(required=False, widget=forms.HiddenInput)
    # Keep newly added, still empty rows across adjustments, including checkbox lists.
    action_rows = forms.MultipleChoiceField(
        required=False, choices=[(key, key) for key in ACTIONS], widget=ActionRowsInput
    )
    name = forms.CharField(max_length=120)
    counts = forms.CharField(widget=forms.HiddenInput)
    team = forms.ModelChoiceField(
        label=_("Set team"),
        required=False,
        queryset=Team.objects.filter(is_active=True),
        empty_label=_("Choose…"),
    )
    priority = forms.ChoiceField(
        label=_("Set priority"),
        required=False,
        choices=[("", _("Choose…")), *Priority.choices],
    )
    table = forms.ModelChoiceField(
        label=_("Look up in decision table"),
        required=False,
        queryset=routing_tables(),
        empty_label=_("Choose…"),
        help_text=_(
            "The latest version supplies the team or priority. "
            "If no row matches, this rule does nothing."
        ),
    )
    note = forms.CharField(
        label=_("Internal note"),
        required=False,
        widget=forms.Textarea,
        max_length=4000,
        help_text="Staff will see this same text on each matching ticket.",
    )
    notify = forms.MultipleChoiceField(
        label=_("Notify by role"),
        choices=RECIPIENTS,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=EMAIL_HELP,
    )
    staff = forms.ModelMultipleChoiceField(
        label=_("Notify named staff"),
        required=False,
        queryset=role_holders(),
        widget=RecipientSelect("role-holders"),
        error_messages={
            "invalid_choice": _("Remove unavailable recipients or remove this action."),
            "invalid_pk_value": _("Remove unavailable recipients or remove this action."),
        },
        help_text=EMAIL_HELP,
    )
    stop = forms.BooleanField(
        label="Stop after this rule applies",
        required=False,
        help_text="Otherwise later rules can change the same team or priority.",
    )

    def __init__(self, request, *, revision=None):
        post = condition_post(request.POST) if request.method == "POST" else None
        action = request.POST.get("adjust")
        super().__init__(None if action else post, initial=_initial(revision))
        if not revision:
            self.fields.pop("expected_revision")
        elif revision.team_id and not revision.team.is_active:
            self.fields["team"].queryset = Team.objects.filter(
                Q(is_active=True) | Q(pk=revision.team_id)
            )
            self.fields["team"].label_from_instance = lambda team: (
                team.name if team.is_active else f"{team.name} (inactive)"
            )
        self.fields["staff"].label_from_instance = staff_label
        if action:
            _redisplay(self, post)
        trigger_focus = attach_triggers(
            self, request, post, revision, action, EventForm.base_fields
        )
        conditions = revision.conditions if revision else {"all": []}
        attach_conditions(
            self,
            request,
            self.catalog,
            conditions,
            action,
            choices=ticket_field_choices(self.catalog),
            post=post,
        )
        self.focus = trigger_focus or self.focus
        self.sample = ConditionSample(request, self.groups, self.catalog)
        self._actions(action)

    def _actions(self, action):
        # The row list controls presentation only. Always show and validate posted
        # values, including conflicting actions and choices from an earlier event.
        rows = self.initial["action_rows"] if action else self["action_rows"].data
        selected = set(rows).intersection(ACTIONS)
        selected.update(key for key in ACTIONS if self[key].value())
        if action:
            for key in ACTIONS:
                if action == f"remove-action-{key}":
                    selected.discard(key)
                    self.focus = "actions"
                elif action == f"add-action-{key}":
                    selected.add(key)
                    self.focus = key

        self.action_fields = []
        self.action_options = []
        self.intake_conflict = not self.changes and "note" in selected
        self.has_direct = bool(selected.intersection(DIRECT_ACTIONS))
        self.has_table = "table" in selected
        self.show_team_warning = "team" in selected or self.has_table
        self.no_tables = not self.has_table and not self.fields["table"].queryset.exists()
        for key in ACTIONS:
            if key in selected:
                self.fields[key].required = True
                self.action_fields.append(self[key])
            elif key == "note" and not self.changes:
                continue
            elif key in DIRECT_ACTIONS and self.has_table:
                continue
            elif key == "table" and (self.has_direct or self.no_tables):
                continue
            else:
                self.action_options.append(self[key])
        self.initial["action_rows"] = [field.name for field in self.action_fields]

    def clean_team(self):
        team = self.cleaned_data["team"]
        if team and not team.is_active:
            raise ValidationError(_("Choose an active team or remove this action."))
        return team

    def clean(self):
        data = super().clean()
        for mode, rows in self.groups:
            if not rows and (
                mode.name != "group0" or (len(self.groups) == 1 and mode.value() == "any")
            ):
                self.add_error(mode.name, _("Add a condition to the group."))
        if self.errors:
            return data
        self.triggers = read_triggers(self)
        self.conditions = read_conditions(self, self.catalog)
        if self.intake_conflict:
            intake = next(
                row["event"] for row in self.trigger_rows if row["event"].value() == Event.CREATED
            )
            self.add_error(
                intake.name, _("Remove internal notes or remove the Ticket raised trigger.")
            )
        if data["table"] and (data["team"] or data["priority"]):
            self.add_error("table", "Choose a table or set the team and priority directly.")
        if not self.action_fields:
            self.focus = "actions"
            self.add_error(None, "Choose at least one action for this rule.")
        return data

    def arguments(self):
        data = self.cleaned_data
        return {
            **{
                key: data[key]
                for key in (
                    "name",
                    "event",
                    "team",
                    "priority",
                    "table",
                    "stop",
                    "reason",
                    "expected_revision",
                )
                if key in data
            },
            "timer": self.triggers[0].get("timer", {}),
            "triggers": self.triggers,
            "note": data.get("note", ""),
            "notify": [
                *data.get("notify", []),
                *(f"staff:{user.pk}" for user in data.get("staff", [])),
            ],
            "conditions": self.conditions,
        }


def _sample_keys(event, catalog):
    """Offer the ticket facts and only those extra answers and changes the list can read."""
    keys = {key for key in catalog if "." not in key}
    rules = Rule.objects.filter(subscribed({event}), retired=False)
    if event != Event.CREATED:
        rules = rules.filter(placement=False)
    for conditions, columns, triggers in rules.values_list(
        "current__conditions", "current__table__current_version__columns", "current__triggers"
    ):
        changes = {
            row["condition"]["field"]
            for row in triggers
            if row["event"] == event and "condition" in row
        }
        for key in test_fields(conditions).union(columns or [], changes):
            if key.startswith(("from.", "to.")):
                name = key.split(".", 1)[1]
                keys.update((f"from.{name}", f"to.{name}"))
            keys.add(key)
    return keys


class TrialForm(EventForm):
    chosen_team = forms.ModelChoiceField(
        label="Team chosen by staff",
        required=False,
        queryset=Team.objects.filter(is_active=True),
        empty_label="Use the default team",
        help_text="A team chosen while logging the ticket takes precedence over rules.",
    )

    def __init__(self, request):
        post = request.POST if request.method == "POST" else None
        refresh = request.POST.get("adjust")
        event = request.POST.get("event", Event.CREATED)
        super().__init__(None if refresh else post, initial={"event": event})
        self.configure_event(request.user)
        if self.changes or self.locations:
            self.fields.pop("chosen_team")
        if "business" in self.fields:
            self.fields["business"].help_text = "Enter the minutes already counted on this basis."
        self.focus = "event" if refresh else ""
        keys = _sample_keys(event, self.catalog)
        # A rule shared with a later event can also check the person assigned
        # at intake. A desk using automatic placement cannot assign one then.
        if event == Event.CREATED and not self.locations and "assignee" in keys:
            self.catalog["assignee"] = assignee_field()
        self.samples = [key for key in self.catalog if key in keys]
        self.ticket_samples = set(self.samples) - {"approval_outcome", "approval_step"}
        for key in self.samples:
            self.fields[key] = sample_field(request, key, self.catalog[key])
        if self.locations and self.changes:
            self.fields["team"].help_text = (
                "If both team and performing laboratory are blank, the trial skips the check "
                "for a move to another laboratory."
            )
        if self.locations:
            self.fields["laboratory"].help_text = (
                "Leave blank to use the team’s laboratory. Choose the recorded laboratory "
                "if the team has moved."
            )
            self.fields[
                "region"
            ].help_text = "Leave blank to use the selected country’s current region."
        if refresh:
            _redisplay(self, post)

    def clean(self):
        data = super().clean()
        check_sample_lists(self, self.samples)
        return data

    def arguments(self):
        data = {key: value_codes(self.cleaned_data[key]) for key in self.samples}
        event = self.cleaned_data["event"]
        team = None
        explicit_team = False
        if event == Event.CREATED:
            category = None
            if data.get("category"):
                category = (
                    RequestCategory.objects.select_related("default_team")
                    .filter(pk=data["category"], is_active=True)
                    .first()
                )
                if category is None:
                    raise ValidationError("Choose an available category.")
                data["group"] = data["group"] or str(category.parent_id)
                data["priority"] = data["priority"] or category.default_priority
            team = (
                self.cleaned_data.get("chosen_team")
                or (category and category.default_team)
                or Team.objects.filter(is_default=True).first()
            )
            assignee = self.cleaned_data.get("assignee")
            if assignee and not (team and team.memberships.filter(user=assignee).exists()):
                raise ValidationError({"assignee": "Choose an active member of the ticket's team."})
            explicit_team = bool(self.cleaned_data.get("chosen_team") or assignee)
        elif team_id := data.get("team") or data.get("to.team"):
            team = Team.objects.filter(pk=team_id, is_active=True).first()
        if self.locations and team and not data.get("laboratory"):
            data["laboratory"] = str(team.laboratory_id)
        if data.get("country") and not data.get("region"):
            if region := region_for_country(data["country"]):
                data["region"] = str(region.pk)
        facts = sample_facts(data, self.catalog)
        return {
            "event": event,
            "facts": facts,
            "priority": facts.get("priority", ""),
            "team": team,
            "explicit_team": explicit_team,
            "timer": self.timer(),
        }
