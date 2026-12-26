"""Administrator summaries and warnings. Resolve the names once per page."""

from django.utils.translation import gettext as _

from core.lookups import role_holders, staff_label
from decision_tables.models import DecisionTableRow
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory

from .conditions import describe_conditions, may_match_restricted
from .fields import event_catalog
from .forms import RECIPIENTS, STATES, TARGETS
from .models import Event, Outcome
from .triggers import trigger_rows


def _trigger(row, catalog):
    event = row["event"]
    if "condition" in row:
        return describe_conditions({"all": [row["condition"]]}, catalog or {})
    timer = row.get("timer")
    if event == Event.TARGET:
        return f"{TARGETS[timer['target']]} target passed"
    if event == Event.ELAPSED:
        unit = "business minutes" if timer["business"] else "minutes"
        return f"{STATES[timer['state']]} for {timer['minutes']} {unit}"
    return Event(event).label


def actions(revision, names):
    parts = []
    if revision.team_id:
        parts.append(f"Set team to {revision.team}")
    if revision.priority:
        parts.append(f"Set priority to {revision.get_priority_display()}")
    if revision.table_id:
        parts.append(f"Look up in {revision.table.name}")
    if revision.note:
        parts.append("Add an internal note")
    if revision.notify:
        people = [names.get(key, "Unavailable account") for key in revision.notify]
        parts.append(_("Send email to %(people)s") % {"people": ", ".join(people)})
    if revision.stop:
        parts.append("Stop after applying")
    return ". ".join(parts) + "."


def describe(revisions, catalog=None, *, actor):
    if not revisions:
        return
    if catalog is None:
        catalog = event_catalog(actor, {row["event"] for r in revisions for row in trigger_rows(r)})
    restricted = list(
        RequestCategory.objects.filter(is_restricted=True, parent__isnull=False).values_list(
            "pk", "parent_id"
        )
    )
    versions = {r.table.current_version_id for r in revisions if r.table_id}
    inactive = set(
        DecisionTableRow.objects.filter(version_id__in=versions, team__is_active=False).values_list(
            "version_id", flat=True
        )
    )
    people = {key.split(":")[1] for r in revisions for key in r.notify if key.startswith("staff:")}
    names = {
        **RECIPIENTS,
        **{
            f"staff:{person.pk}": staff_label(person)
            for person in role_holders().filter(pk__in=people)
        },
    }
    for r in revisions:
        r.when = " or ".join(_trigger(row, catalog) for row in trigger_rows(r))
        r.criteria = describe_conditions(r.conditions, catalog)
        r.actions = actions(r, names)
        r.warnings = []
        version = r.table.current_version if r.table_id else None
        if r.team_id and not r.team.is_active:
            r.warnings.append("Inactive team. This rule will be skipped.")
        if version and version.pk in inactive:
            r.warnings.append("A table row names an inactive team. That match will be skipped.")
        if "Unavailable condition" in r.criteria or "Unavailable condition" in r.when:
            r.warnings.append("Review the unavailable condition.")
        if (r.team_id or (version and "team" in version.outputs)) and may_match_restricted(
            r.conditions, restricted
        ):
            r.warnings.append(
                "May move restricted tickets. The team determines which staff can read them."
            )


def step_summary(step, *, catalog=None):
    # A trial runs one event. Keep just that event's filters and timer labels.
    rows = [row for row in trigger_rows(step.revision) if row["event"] == step.event]
    return {
        "step": step,
        "outcome": Outcome(step.outcome).label,
        "priority": Priority(step.priority).label if step.priority else "",
        "event": " or ".join(_trigger(row, catalog) for row in rows),
    }
