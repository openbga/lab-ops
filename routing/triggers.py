"""Alternative ticket events. A change filter belongs to one trigger, not the whole rule."""

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils.translation import gettext as _

from desk.models import Status

from .conditions import validate_conditions
from .models import Event

MAX_TRIGGERS = 20
STATES = frozenset({"unassigned", *Status.values}) - {Status.CLOSED}
CHANGE_KEYS = {
    Event.PRIORITY: ("to.priority",),
    Event.CATEGORY: ("to.category", "to.group"),
    Event.STATUS: ("to.status",),
    Event.ASSIGNED: ("to.team", "to.assignee"),
}


def trigger_rows(revision):
    """Existing revisions and simple subscriptions use just the original event and timer."""
    return revision.triggers or [{"event": revision.event, "timer": revision.timer}]


def subscribed(events):
    """Filter a Rule queryset by any event, without repeating rules with several matches."""
    query = Q(current__event__in=events)
    for event in events:
        query |= Q(current__triggers__contains=[{"event": event}])
    return query


def trigger_fields(event, catalog):
    """Only changes supplied by this event can be tested on its trigger."""
    if event == Event.ANSWER:
        return {key: field for key, field in catalog.items() if key.startswith("to.answer.")}
    return {key: catalog[key] for key in CHANGE_KEYS.get(event, ()) if key in catalog}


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


def trigger_events(rows):
    """Check shape before looking up the actor's catalog."""
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_TRIGGERS:
        raise ValidationError(
            _("Choose between 1 and %(limit)s triggers.") % {"limit": MAX_TRIGGERS}
        )
    events = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or row.keys() - {"event", "timer", "condition"}
            or row.get("event") not in Event.values
        ):
            raise ValidationError("Choose a ticket event and whether matching ends the pass.")
        events.add(row["event"])
    return events


def validate_triggers(rows, catalog):
    """Return fresh, canonical JSON without logging any submitted values."""
    trigger_events(rows)
    result = []
    for row in rows:
        event = row["event"]
        trigger = {"event": event}
        if timer := validate_timer(event, row.get("timer")):
            trigger["timer"] = timer
        if "condition" in row:
            condition = row["condition"]
            if not isinstance(condition, dict) or condition.get("op") != "eq":
                raise ValidationError(_("Choose the new value for this trigger."))
            fields = trigger_fields(event, catalog)
            checked = validate_conditions({"all": [condition]}, fields)
            trigger["condition"] = checked["all"][0]
        if trigger in result:
            raise ValidationError(_("Remove the duplicate trigger or change its settings."))
        result.append(trigger)
    return result
