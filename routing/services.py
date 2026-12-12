"""Publish one ordered set of ticket rules. Only the list order and revision heads change."""

import re
from hashlib import sha256

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.crypto import constant_time_compare

from accounts.acting import hold_actor
from accounts.models import User
from accounts.roles import ROLES, require_role
from core.audit import record_event
from decision_tables.models import DecisionTable
from desk.models import Status
from jobs.actor import system_account_ids
from taxonomy.choices import Priority
from teams.models import Team

from .conditions import directory_conditions_available, validate_conditions
from .fields import event_catalog
from .locks import hold_rules
from .models import Event, Operation, Rule, RuleRevision

STALE = "The rules changed. Reload and review the current list before saving."
RECIPIENTS = frozenset({"assignee", "members", "leads", "owner"})
STATES = frozenset({"unassigned", *Status.values}) - {Status.CLOSED}


def ordering_key(rules):
    """Carry the order **and** the revisions the administrator compared when moving one."""
    return sha256(",".join(f"{r.pk}/{r.current_id}" for r in rules).encode("ascii")).hexdigest()


def _text(value, field, limit, *, optional=False):
    if not isinstance(value, str) or "\0" in value:
        raise ValidationError({field: "Enter text."})
    value = value.strip()
    if not optional and not value:
        raise ValidationError({field: "This field is required."})
    if len(value) > limit:
        raise ValidationError({field: f"Use at most {limit} characters."})
    return value


def _editor(actor, reason):
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied
    require_role(current, "admin")
    reason = _text(reason, "reason", 1000)
    hold_rules(writing=True)
    return current, reason


def _current(rule, expected_revision):
    # hold_rules serializes all list operations, including insertions.
    current = (
        Rule.objects.select_related("current")
        .filter(pk=rule.pk, retired=False, placement=False)
        .first()
    )
    if (
        current is None
        or type(expected_revision) is not int
        or current.current.number != expected_revision
    ):
        raise ValidationError(STALE)
    return current


def _recipients(values):
    if not isinstance(values, (list, tuple)) or not all(isinstance(v, str) for v in values):
        raise ValidationError("Choose staff or a group of recipients.")
    result = list(dict.fromkeys(values))
    ids = []
    for item in result:
        if item not in RECIPIENTS:
            if not re.fullmatch(r"staff:[1-9][0-9]{0,18}", item):
                raise ValidationError("Choose a recipient from the list.")
            ids.append(int(item[6:]))
    if len(ids) > 100:
        raise ValidationError("Choose up to 100 individual staff members.")
    if ids:
        count = (
            User.objects.filter(
                pk__in=ids, client__isnull=True, is_active=True, groups__name__in=ROLES
            )
            .exclude(pk__in=system_account_ids())
            .distinct()
            .count()
        )
        if count != len(ids):
            raise ValidationError("Choose active staff accounts.")
    return result


def validate_timer(event, timer):
    """Only events subscribed to a clock or a state can have timing settings."""
    if timer is None:
        timer = {}
    if not isinstance(timer, dict):
        raise ValidationError("Choose when the rule runs.")
    if event == Event.ELAPSED:
        if not (
            timer.keys() == {"state", "minutes", "business"}
            and isinstance(timer["state"], str)
            and timer["state"] in STATES
            and type(timer["minutes"]) is int
            and 1 <= timer["minutes"] <= 525600
            and type(timer["business"]) is bool
        ):
            raise ValidationError("Choose a state, a duration in minutes and how to count it.")
    elif event == Event.TARGET:
        if timer.keys() != {"target"} or timer["target"] not in ("response", "resolution"):
            raise ValidationError("Choose a service clock.")
    elif timer:
        raise ValidationError("Only a timed event can specify a clock or duration.")
    return timer.copy()


def routing_tables():
    return DecisionTable.objects.filter(
        purpose=DecisionTable.Purpose.ROUTING, current_version__isnull=False
    )


def _configuration(
    *,
    actor,
    name,
    conditions,
    event=Event.CREATED,
    team=None,
    priority="",
    table=None,
    stop=False,
    note="",
    notify=(),
    timer=None,
):
    if event not in Event.values or type(stop) is not bool:
        raise ValidationError("Choose a ticket event and whether matching ends the pass.")
    name = _text(name, "name", 120)
    note = _text(note, "note", 4000, optional=True)
    if event == Event.CREATED and (note or notify):
        raise ValidationError("A new ticket rule can only set its team or priority.")
    if priority != "" and priority not in Priority.values:
        raise ValidationError({"priority": "Choose a priority."})
    if table is not None:
        if team is not None or priority:
            raise ValidationError("Use a table or set the team and priority directly.")
        if (
            not isinstance(table, DecisionTable)
            or not routing_tables().filter(pk=table.pk).exists()
        ):
            raise ValidationError({"table": "Choose a published ticket routing table."})
    if team is not None and (
        not isinstance(team, Team) or not Team.objects.filter(pk=team.pk, is_active=True).exists()
    ):
        raise ValidationError({"team": "Choose an active team."})
    recipients = _recipients(notify)
    if not (team or priority or table or note or recipients):
        raise ValidationError("Choose at least one action for this rule.")
    return dict(
        name=name,
        event=event,
        conditions=validate_conditions(conditions, event_catalog(actor, {event})),
        team_id=team.pk if team else None,
        priority=priority,
        table_id=table.pk if table else None,
        stop=stop,
        note=note,
        notify=recipients,
        timer=validate_timer(event, timer),
    )


def _copy(revision):
    return {
        k: getattr(revision, k)
        for k in (
            "name",
            "event",
            "conditions",
            "team_id",
            "priority",
            "table_id",
            "stop",
            "note",
            "notify",
            "timer",
        )
    }


def _reference(rule):
    if not rule.current_id:
        return {}
    return {"revision": rule.current.number, "position": rule.position, "event": rule.current.event}


def _publish(rule, config, operation, actor, reason, *, position=None):
    before = _reference(rule)
    if position is not None:
        rule.position = position
    rule.retired = operation == Operation.RETIRED
    rule.current = RuleRevision.objects.create(
        rule=rule,
        number=before.get("revision", 0) + 1,
        operation=operation,
        position=rule.position,
        actor=actor,
        reason=reason,
        **config,
    )
    rule.save(update_fields=["current", "position", "retired"])
    record_event(
        actor=actor,
        action=f"ticket_rule.{operation}",
        obj=rule,
        before=before,
        after=_reference(rule),
        reason=reason,
    )
    return rule


@transaction.atomic
def create_rule(*, actor, reason, **definition):
    actor, reason = _editor(actor, reason)
    config = _configuration(actor=actor, **definition)
    rule = Rule.objects.create(
        position=Rule.objects.filter(placement=False, retired=False).count() + 1
    )
    return _publish(rule, config, Operation.CREATED, actor, reason)


@transaction.atomic
def change_rule(*, actor, rule, expected_revision, reason, **definition):
    actor, reason = _editor(actor, reason)
    rule = _current(rule, expected_revision)
    config = _configuration(actor=actor, **definition)
    if not directory_conditions_available(actor, rule.current.conditions):
        raise PermissionDenied
    if config == _copy(rule.current):
        raise ValidationError("Change at least one setting before saving.")
    return _publish(rule, config, Operation.CHANGED, actor, reason)


@transaction.atomic
def move_rule(*, actor, rule, expected_revision, reason, position, expected_order):
    actor, reason = _editor(actor, reason)
    rule = _current(rule, expected_revision)
    rules = list(Rule.objects.filter(placement=False, retired=False))
    if not expected_order or not constant_time_compare(ordering_key(rules), expected_order):
        raise ValidationError(STALE)
    if type(position) is not int or not 1 <= position <= len(rules) or rule.position == position:
        raise ValidationError({"position": "Choose a different position in the list."})
    for item in rules:
        if position <= item.position < rule.position:
            item.position += 1
        elif rule.position < item.position <= position:
            item.position -= 1
    moved = [
        r
        for r in rules
        if r.pk != rule.pk
        and min(position, rule.position) <= r.position <= max(position, rule.position)
    ]
    Rule.objects.bulk_update(moved, ["position"])
    return _publish(rule, _copy(rule.current), Operation.MOVED, actor, reason, position=position)


@transaction.atomic
def retire_rule(*, actor, rule, expected_revision, reason):
    from django.db.models import F

    actor, reason = _editor(actor, reason)
    rule = _current(rule, expected_revision)
    Rule.objects.filter(placement=False, position__gt=rule.position).update(
        position=F("position") - 1
    )
    return _publish(rule, _copy(rule.current), Operation.RETIRED, actor, reason, position=0)
