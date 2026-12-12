"""The time panel in the ticket's authorized reading, including past corrections."""

from datetime import timedelta

from desk.models import Status
from service_levels.templatetags.clocks import duration

from . import policy


def time_summary(ticket, user, supervisor):
    """Read each chain once. Only its latest member contributes to the totals."""
    records = (
        ticket.time_entries.select_related("person", "actor", "entry")
        .only(
            "person__first_name",
            "person__last_name",
            "person__username",
            "actor__first_name",
            "actor__last_name",
            "actor__username",
            "entry__kind",
            "minutes",
            "worked_on",
            "recorded_at",
            "work_note",
            "reason",
            "replaces_id",
        )
        .order_by("-pk")
    )
    people = {}
    entries = []
    replaced = {}
    for record in records:
        if record.pk in replaced:
            earlier = replaced.pop(record.pk)
            earlier.append(record)
        else:
            earlier = []
            entries.append(
                {
                    "current": record,
                    "earlier": earlier,
                    "can_correct": supervisor or record.person_id == user.pk,
                }
            )
            people[record.person] = people.get(record.person, 0) + record.minutes
        if record.replaces_id:
            replaced[record.replaces_id] = earlier
    total = sum(people.values())
    elapsed = ""
    if ticket.resolved_at:
        minutes = (ticket.resolved_at - ticket.created_at) // timedelta(minutes=1)
        elapsed = duration(minutes) if minutes else "Less than 1 min"
    return {
        "total": total,
        "people": people.items(),
        "entries": entries,
        "elapsed": elapsed,
        "needed": not total
        and ticket.status not in (Status.RESOLVED, Status.CLOSED)
        and policy.required(ticket),
    }
