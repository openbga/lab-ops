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
from .services import validate_timer


class Busy(ValidationError):
    """The whole save can be tried again without an intervening change to the rule."""


@dataclass(frozen=True, slots=True)
class Step:
    revision: RuleRevision
    matched: bool
    outcome: Outcome
    team: Team | None = None
    priority: str = ""
    table_version: DecisionTableVersion | None = None
    table_row: DecisionTableRow | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    team: Team | None
    priority: str
    steps: tuple[Step, ...]


def published(events):
    """Read the ordered heads and both kinds of revision together, once for this event."""
    hold_rules()
    rules = Rule.objects.filter(retired=False, current__event__in=events).select_related(
        "current__team", "current__table__current_version"
    )
    if Event.CREATED in events:
        rules = rules.order_by("-placement", "position", "pk")
    return [rule.current for rule in rules]


def _step(revision, facts, explicit_team, looked_up, *, original_team, laboratory_id, regional):
    if not matches(revision.conditions, facts):
        return Step(revision, False, Outcome.UNMATCHED)
    if facts.get("status") == Status.CLOSED:
        return Step(revision, True, Outcome.CLOSED)
    version = row = None
    if revision.table_id:
        if revision.table.purpose != DecisionTable.Purpose.ROUTING:
            raise ValidationError("Choose a published ticket routing table.")
        version = revision.table.current_version
        if version.pk not in looked_up:
            looked_up[version.pk] = lookup(version, facts)
        row = looked_up[version.pk]
        if row is None:
            return Step(revision, True, Outcome.NO_ROW, table_version=version)
    action = row or revision
    target = action.team
    if target is not None and not target.is_active:
        return Step(revision, True, Outcome.INACTIVE, table_version=version, table_row=row)
    if target is not None and revision.event != Event.CREATED and target != original_team:
        # A move to another laboratory needs a human decision and a reason. Even within
        # the laboratory, correcting a form must not quietly replace a placement.
        if (laboratory_id is not None and target.laboratory_id != laboratory_id) or (
            revision.event == Event.ANSWER and regional
        ):
            return Step(revision, True, Outcome.REVIEW, table_version=version, table_row=row)
    if explicit_team and target is not None:
        if not (action.priority or revision.note or revision.notify):
            return Step(revision, True, Outcome.KEPT, table_version=version, table_row=row)
        target = None
    return Step(revision, True, Outcome.APPLIED, target, action.priority, version, row)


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
    revisions,
    facts,
    *,
    team,
    priority,
    explicit_team=False,
    for_write=True,
    occurrences=None,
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
    for revision in revisions:
        if revision.event == Event.ANSWER and regional is None:
            regional = locations_enabled()
        if occurrences is not None and occurrences[revision.rule_id] in stopped:
            continue
        step = _step(
            revision,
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
            if revision.stop:
                if occurrences is None:
                    break
                stopped.add(occurrences[revision.rule_id])
    if for_write:
        _hold_destinations(steps)
    return Decision(team, priority, tuple(steps))


def _due(revision, timer):
    if revision.event == Event.TARGET:
        return revision.timer == timer
    if revision.event == Event.ELAPSED:
        return (
            revision.timer["state"] == timer["state"]
            and revision.timer["business"] == timer["business"]
            and revision.timer["minutes"] <= timer["minutes"]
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
    return decide(
        (r for r in revisions if _due(r, timer)),
        facts,
        team=team,
        priority=priority,
        explicit_team=explicit_team and event == Event.CREATED,
        laboratory_id=int(facts["laboratory"]) if "laboratory" in facts else None,
        for_write=False,
    )
