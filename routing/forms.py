"""Administrator forms for ticket rules and a read-only trial of the active list."""

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q

from core.forms import REASON_HELP
from core.lookups import RemoteSelectMultiple, role_holders, staff_label
from desk.models import Status
from locations.models import region_for_country
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory
from teams.models import Team

from .conditions import test_fields
from .editor import attach_conditions, read_conditions
from .facts import sample_facts
from .fields import event_catalog
from .models import Event, Rule
from .pickers import value_codes, value_field
from .services import routing_tables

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
        "event": revision.event,
        **revision.timer,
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
        widget=forms.NumberInput(attrs={"unit": "minutes"}),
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


class RuleForm(ReasonForm, EventForm):
    name = forms.CharField(max_length=120)
    counts = forms.CharField(widget=forms.HiddenInput)
    team = forms.ModelChoiceField(
        label="Set team",
        required=False,
        queryset=Team.objects.filter(is_active=True),
        empty_label="Leave team unchanged",
    )
    priority = forms.ChoiceField(
        label="Set priority",
        required=False,
        choices=[("", "Leave priority unchanged"), *Priority.choices],
    )
    table = forms.ModelChoiceField(
        label="Look up in decision table",
        required=False,
        queryset=routing_tables(),
        empty_label="No lookup",
        help_text="Only ticket routing tables are available. Leave team and priority unchanged. "
        "The latest version applies.",
    )
    note = forms.CharField(
        label="Internal note",
        required=False,
        widget=forms.Textarea,
        max_length=4000,
        help_text="Staff will see this same text on each matching ticket.",
    )
    notify = forms.MultipleChoiceField(
        label="Notify by role",
        choices=RECIPIENTS,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    staff = forms.ModelMultipleChoiceField(
        label="Notify named staff",
        required=False,
        queryset=role_holders(),
        widget=RemoteSelectMultiple("role-holders"),
        help_text="Only people who can open the ticket receive its number. No ticket text is sent.",
    )
    stop = forms.BooleanField(
        label="Stop after this rule applies",
        required=False,
        help_text="Otherwise later rules can change the same team or priority.",
    )

    def __init__(self, request, *, revision=None):
        post = request.POST if request.method == "POST" else None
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
        self.configure_event(request.user)
        if not self.changes:
            for name in ("note", "notify", "staff"):
                self.fields.pop(name)
        conditions = revision.conditions if revision else {"all": []}
        attach_conditions(self, request, self.catalog, conditions, action)

    def clean_team(self):
        team = self.cleaned_data["team"]
        if team and not team.is_active:
            raise ValidationError("Choose an active team or leave the team unchanged.")
        return team

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        self.conditions = read_conditions(self, self.catalog)
        if data["table"] and (data["team"] or data["priority"]):
            self.add_error("table", "Choose a table or set the team and priority directly.")
        if not any(
            data.get(key) for key in ("team", "priority", "table", "note", "notify", "staff")
        ):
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
            "timer": self.timer(),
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
    rules = Rule.objects.filter(retired=False, current__event=event)
    if event != Event.CREATED:
        rules = rules.filter(placement=False)
    for conditions, columns in rules.values_list(
        "current__conditions", "current__table__current_version__columns"
    ):
        for key in test_fields(conditions).union(columns or []):
            if key.startswith(("from.", "to.")):
                name = key.split(".", 1)[1]
                keys.update((f"from.{name}", f"to.{name}"))
            keys.add(key)
    return [key for key in catalog if key in keys]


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
        self.samples = _sample_keys(event, self.catalog)
        self.ticket_samples = set(self.samples) - {"approval_outcome", "approval_step"}
        for key in self.samples:
            field = self.catalog[key]
            self.fields[key] = value_field(
                request, key, field, label=field.label, multiple=field.multiple, required=False
            )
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

    def arguments(self):
        data = {key: value_codes(self.cleaned_data[key]) for key in self.samples}
        event = self.cleaned_data["event"]
        team = None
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
            "explicit_team": bool(self.cleaned_data.get("chosen_team")),
            "timer": self.timer(),
        }
