"""One pass over an event. Each predicate and table reads the same, immutable input.

A pass has no write effects. The caller records its steps and commits its result with the
originating change. Trying a set of rules takes the same path without acquiring team locks.
"""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, transaction

from accounts.models import User
from accounts.roles import require_role
from decision_tables.models import DecisionTable, DecisionTableRow, DecisionTableVersion
from decision_tables.services import lookup
from desk.models import Status
from jobs.locks import is_lock_unavailable, share_lock
from locations.models import locations_enabled
from taxonomy.choices import Priority
from teams.models import Team

from .conditions import matches
from .facts import Facts
from .fields import validate_directory_values
from .locks import hold_rules
from .models import Event, Outcome, Rule, RuleRevision
from .triggers import subscribed, trigger_rows, validate_timer


class Busy(ValidationError):
    """The whole save can be tried again without an intervening change to the rule."""


@dataclass(frozen=True, slots=True)
class Trigger:
    revision: RuleRevision
    event: str
    accepted: bool = True
    occurrence: str = ""


@dataclass(frozen=True, slots=True)
class Step:
    trigger: Trigger
    matched: bool
    outcome: Outcome
    team: Team | None = None
    priority: str = ""
    table_version: DecisionTableVersion | None = None
    table_row: DecisionTableRow | None = None

    @property
    def revision(self):
        return self.trigger.revision

    @property
    def event(self):
        return self.trigger.event


@dataclass(frozen=True, slots=True)
class Decision:
    team: Team | None
    priority: str
    steps: tuple[Step, ...]


def published(events):
    """Read the ordered heads and both kinds of revision together, once for this event."""
    hold_rules()
    rules = Rule.objects.filter(subscribed(events), retired=False).select_related(
        "current__team", "current__table__current_version"
    )
    if Event.CREATED in events:
        rules = rules.order_by("-placement", "position", "pk")
    return [rule.current for rule in rules]


def triggered(revisions, events, facts, *, timer=None):
    """An edit can change several fields. Attribute one run to the first matching trigger.

    If no value filter passes, keep one unmatched run for the first event considered,
    as for a rule whose shared conditions fail.
    """
    for revision in revisions:
        first = None
        for row in trigger_rows(revision):
            event = row["event"]
            if event not in events or (timer is not None and not _due(row, timer)):
                continue
            if first is None:
                first = event
            if "condition" not in row or matches({"all": [row["condition"]]}, facts):
                yield Trigger(revision, event)
                break
        else:
            if first is not None:
                yield Trigger(revision, first, accepted=False)


def _step(trigger, facts, explicit_team, looked_up, *, original_team, laboratory_id, regional):
    revision = trigger.revision
    if not trigger.accepted or not matches(revision.conditions, facts):
        return Step(trigger, False, Outcome.UNMATCHED)
    if facts.get("status") == Status.CLOSED:
        return Step(trigger, True, Outcome.CLOSED)
    version = row = None
    if revision.table_id:
        if revision.table.purpose != DecisionTable.Purpose.ROUTING:
            raise ValidationError("Choose a published ticket routing table.")
        version = revision.table.current_version
        if version.pk not in looked_up:
            looked_up[version.pk] = lookup(version, facts)
        row = looked_up[version.pk]
        if row is None:
            return Step(trigger, True, Outcome.NO_ROW, table_version=version)
    action = row or revision
    target = action.team
    if target is not None and not target.is_active:
        return Step(trigger, True, Outcome.INACTIVE, table_version=version, table_row=row)
    if target is not None and trigger.event != Event.CREATED and target != original_team:
        # A move to another laboratory needs a human decision and a reason. Even within
        # the laboratory, correcting a form must not quietly replace a placement.
        if (laboratory_id is not None and target.laboratory_id != laboratory_id) or (
            trigger.event == Event.ANSWER and regional
        ):
            return Step(trigger, True, Outcome.REVIEW, table_version=version, table_row=row)
    if explicit_team and target is not None:
        if not (action.priority or revision.note or revision.notify):
            return Step(trigger, True, Outcome.KEPT, table_version=version, table_row=row)
        target = None
    return Step(trigger, True, Outcome.APPLIED, target, action.priority, version, row)


def _hold_destinations(steps):
    """Keep the chosen teams active through commit, even if an editor changed a team.

    A desk save may already hold a different team. Do not wait for an editor or an
    assignment holding the second one in the opposite order.
    """
    destinations = {
        step.team.pk: step.team.laboratory_id for step in steps if step.team is not None
    }
    if not destinations:
        return
    try:
        with transaction.atomic():
            share_lock(Team, destinations, nowait=True)
    except OperationalError as exc:
        if not is_lock_unavailable(exc):
            raise
        raise Busy("A routing team is busy. Try saving again.") from exc
    current = Team.objects.filter(pk__in=destinations, is_active=True).values_list(
        "pk", "laboratory_id"
    )
    if dict(current) != destinations:
        raise Busy("A routing team changed. Review the ticket and save again.")


def decide(
    triggers,
    facts,
    *,
    team,
    priority,
    explicit_team=False,
    for_write=True,
    laboratory_id=None,
):
    """The last applied value per field wins. Neither result feeds back into the facts."""
    if not isinstance(facts, Facts):
        raise TypeError("A rule pass needs typed ticket facts.")
    steps, looked_up = [], {}
    original_team = team
    if laboratory_id is None and original_team is not None:
        laboratory_id = original_team.laboratory_id
    # Due timers can share one reading without one state entry suppressing a separate
    # clock expiry. Each logical event has its own stop marker.
    stopped = set()
    regional = None
    for trigger in triggers:
        if trigger.event == Event.ANSWER and regional is None:
            regional = locations_enabled()
        if trigger.occurrence in stopped:
            continue
        step = _step(
            trigger,
            facts,
            explicit_team,
            looked_up,
            original_team=original_team,
            laboratory_id=laboratory_id,
            regional=regional,
        )
        steps.append(step)
        if step.outcome == Outcome.APPLIED:
            team = step.team or team
            priority = step.priority or priority
            if step.revision.stop:
                if not trigger.occurrence:
                    break
                stopped.add(trigger.occurrence)
    if for_write:
        _hold_destinations(steps)
    return Decision(team, priority, tuple(steps))


def _due(row, timer):
    if row["event"] == Event.TARGET:
        return row["timer"] == timer
    if row["event"] == Event.ELAPSED:
        return (
            row["timer"]["state"] == timer["state"]
            and row["timer"]["business"] == timer["business"]
            and row["timer"]["minutes"] <= timer["minutes"]
        )
    return True


@transaction.atomic
def try_rules(
    *, actor, facts, team=None, priority="", explicit_team=False, event=Event.CREATED, timer=None
):
    """An administrator may supply sample values, never the id of a ticket to inspect."""
    current = User.objects.filter(pk=getattr(actor, "pk", None)).first()
    if current is None:
        raise PermissionDenied
    require_role(current, "admin")
    if event not in Event.values or (priority and priority not in Priority.values):
        raise ValidationError("Choose an event and a priority.")
    if event != Event.APPROVAL and ("approval_outcome" in facts or "approval_step" in facts):
        raise ValidationError("Choose the approval decision event to try these sample values.")
    timer = validate_timer(event, timer)
    revisions = published([event])
    validate_directory_values(current, facts)
    if event == Event.CREATED and isinstance(facts, Facts):
        # Mixed rules can test current status and team. Intake always starts open
        # with the team selected before automation, including in a placement trial.
        initial = {**facts, "status": Status.OPEN}
        if team is not None:
            initial["team"] = str(team.pk)
        facts = Facts(initial, facts.kinds)
    return decide(
        triggered(revisions, [event], facts, timer=timer),
        facts,
        team=team,
        priority=priority,
        explicit_team=explicit_team and event == Event.CREATED,
        laboratory_id=int(facts["laboratory"]) if "laboratory" in facts else None,
        for_write=False,
    )
