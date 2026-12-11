"""One pass over an event. Each predicate and table reads the same, immutable input.

A pass has no write effects. The caller records its steps and commits its result with the
originating change. Trying a set of rules takes the same path without acquiring team locks.
"""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, transaction

from accounts.models import User
from accounts.roles import require_role
from decision_tables.models import DecisionTableRow, DecisionTableVersion
from decision_tables.services import lookup
from desk.models import Status
from jobs.locks import is_lock_unavailable, share_lock
from taxonomy.choices import Priority
from teams.models import Team

from .conditions import matches
from .facts import Facts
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
    return [rule.current for rule in rules]


def _step(revision, facts, explicit_team, looked_up):
    if not matches(revision.conditions, facts):
        return Step(revision, False, Outcome.UNMATCHED)
    if facts.get("status") == Status.CLOSED:
        return Step(revision, True, Outcome.CLOSED)
    version = row = None
    if revision.table_id:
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
    if explicit_team and target is not None:
        if not action.priority:
            return Step(revision, True, Outcome.KEPT, table_version=version, table_row=row)
        target = None
    return Step(revision, True, Outcome.APPLIED, target, action.priority, version, row)


def _hold_destinations(steps):
    """Keep the chosen teams active through commit, even if an editor changed a team.

    A desk save may already hold a different team. Do not wait for an editor or an
    assignment holding the second one in the opposite order.
    """
    ids = {step.team.pk for step in steps if step.team is not None}
    if not ids:
        return
    try:
        with transaction.atomic():
            share_lock(Team, ids, nowait=True)
    except OperationalError as exc:
        if not is_lock_unavailable(exc):
            raise
        raise Busy("A routing team is busy. Try saving again.") from exc
    if Team.objects.filter(pk__in=ids, is_active=True).count() != len(ids):
        raise Busy("A routing team changed. Review the ticket and save again.")


def decide(
    revisions, facts, *, team, priority, explicit_team=False, for_write=True, occurrences=None
):
    """The last applied value per field wins. Neither result feeds back into the facts."""
    if not isinstance(facts, Facts):
        raise TypeError("A rule pass needs typed ticket facts.")
    steps, looked_up = [], {}
    # Due timers can share one reading without one state entry suppressing a separate
    # clock expiry. Each logical event has its own stop marker.
    stopped = set()
    for revision in revisions:
        if occurrences is not None and occurrences[revision.rule_id] in stopped:
            continue
        step = _step(revision, facts, explicit_team, looked_up)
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
    timer = validate_timer(event, timer)
    return decide(
        (r for r in published([event]) if _due(r, timer)),
        facts,
        team=team,
        priority=priority,
        explicit_team=explicit_team and event == Event.CREATED,
        for_write=False,
    )
