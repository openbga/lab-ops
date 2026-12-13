"""Words for a request's timeline events (RequestEntry of kind event), from their codes and ids.
Event data holds ids and codes only; names are looked up here, for the page that shows them."""

from datetime import datetime

from accounts.models import User
from core.countries import COUNTRIES
from locations.models import PerformingLaboratory, Region
from locations.timezones import display_time, reader_zone
from pickups.models import PickupStatus
from request_forms.models import CHOICE_KINDS, FieldValue
from routing.models import RuleRevision
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory
from teams.models import Team

from .models import Channel, ComplaintDecision, EntryKind, FulfilmentStatus, Status

COUNTRY = {"": "No country recorded", **dict(COUNTRIES)}
STATUS = dict(Status.choices)
FULFILMENT = dict(FulfilmentStatus.choices)
PICKUP = dict(PickupStatus.choices)
PRIORITY = dict(Priority.choices)
CHANNEL = dict(Channel.choices)
DECISION = dict(ComplaintDecision.choices)


def _name(user):
    return (user.get_full_name() or user.get_username()) if user else "nobody"


def placement_correction(ticket, entries):
    """Newest first. A reasoned move settles earlier changes, an assignee change does not."""
    fields = set()
    for entry in entries:
        if entry.event_action == "laboratory_transferred" or entry.event_data.get(
            "placement_revision_id"
        ):
            break
        if entry.event_action == "country_corrected":
            return "the country was corrected"
        if entry.event_action == "form_values_changed":
            fields.update(entry.event_data["fields"])
    if (
        fields
        and FieldValue.objects.filter(
            filled_form__request=ticket,
            key__in=fields,
            kind__in=CHOICE_KINDS,
            holds_patient_information=False,
            field__holds_patient_information=False,
            superseded_at__isnull=True,
        ).exists()
    ):
        return "a form choice changed"
    return ""


def describe(entries):
    """Attach `.phrase` to every event entry of `entries` (a list) and return the list."""
    events = [e for e in entries if e.kind == EntryKind.EVENT]
    team_ids, user_ids, laboratory_ids = set(), set(), set()
    for event in events:
        data = event.event_data
        if event.event_action == "laboratory_transferred":
            laboratory_ids.update((data["old_laboratory_id"], data["laboratory_id"]))
        team_ids.update(v for k, v in data.items() if k.endswith("team_id") and v)
        user_ids.update(v for k, v in data.items() if k.endswith("assignee_id") and v)
    teams = Team.objects.in_bulk(team_ids)
    users = User.objects.in_bulk(user_ids)
    laboratories = PerformingLaboratory.objects.in_bulk(laboratory_ids)
    rules = _rule_names(
        {e.event_data.get(k) for e in events for k in ("rule_revision_id", "placement_revision_id")}
    )
    for event in events:
        if event.event_action == "rule_applied":
            data = event.event_data
            phrases = [rules.get(data.get("rule_revision_id"), "Ticket rule")]
            if data.get("team_id") in teams:
                phrases.append(f"team {teams[data['team_id']]}")
            if data.get("priority") in PRIORITY:
                phrases.append(f"priority {PRIORITY[data['priority']]}")
            if data.get("note_id"):
                phrases.append("internal note added")
            if "notified" in data:
                phrases.append(f"notices requested {data['notified']}")
            event.phrase = " · ".join(phrases)
        else:
            event.phrase = _phrase(event.event_action, event.event_data, teams, users, laboratories)
            if revision := event.event_data.get("placement_revision_id"):
                event.phrase += f" · Exception to {rules[revision]}"
    return entries


def _rule_names(ids):
    """Resolve names as published, in one read for every event on the page."""
    return {
        pk: f"{name} (revision {number})"
        for pk, name, number in RuleRevision.objects.filter(pk__in=ids - {None}).values_list(
            "pk", "name", "number"
        )
    }


def _phrase(action, data, teams, users, laboratories):
    if action == "created":
        return f"Logged ({CHANNEL.get(data.get('channel'), 'other')})"
    if action == "approval.decided":
        return {
            "approved": "Approval step approved",
            "changes": "Approval step approved with changes",
            "declined": "Approval step declined",
        }.get(data.get("outcome"), "Approval decision recorded")
    if action == "approval.client_change":
        return "Client approval requested for a change"
    if action == "approval.requested":
        return "Approval requested again"
    if action == "approval.withdrawn":
        return "Approval request withdrawn"
    if action in ("task_added", "task_done", "task_cancelled"):
        verb = {"task_added": "added", "task_done": "finished", "task_cancelled": "cancelled"}
        return f"Task {data['task_id']} {verb[action]}"
    if action == "country_corrected":
        return (
            f"Country corrected from {COUNTRY[data['old_country']]} to {COUNTRY[data['country']]}"
        )
    if action == "laboratory_transferred":
        old = laboratories[data["old_laboratory_id"]]
        new = laboratories[data["laboratory_id"]]
        return f"Performing laboratory changed from {old} to {new}"
    if action == "assigned":
        team = teams.get(data.get("team_id"))
        person = users.get(data.get("assignee_id"))
        if data.get("team_id") != data.get("old_team_id"):
            moved = f"Moved to {team}" if team else "Moved to another team"
            return f"{moved}, assigned to {_name(person)}" if person else moved
        return f"Assigned to {_name(person)}" if person else "Assignee cleared"
    if action == "duplicate_linked":
        return "A duplicate ticket was linked"
    if action == "pickup_changed":
        return f"Pickup changed from {PICKUP[data['old']]} to {PICKUP[data['new']]}"
    if action == "pickup_missed":
        return "Pickup window missed"
    if action == "fulfilment_changed":
        if data["old"] == data["new"]:
            return f"Supplied quantities updated ({FULFILMENT[data['new']]})"
        return f"Fulfilment changed from {FULFILMENT[data['old']]} to {FULFILMENT[data['new']]}"
    if action == "status_changed":
        phrase = f"Status: {STATUS.get(data.get('old'))} → {STATUS.get(data.get('new'))}"
        if data.get("duplicate"):
            phrase += " (duplicate)"
        if data.get("automatic"):  # desk.services.close_resolved_automatically
            days = data.get("after_days")
            unit = "day" if days == 1 else "days"
            when = f" {days} {unit} after it was resolved" if isinstance(days, int) else ""
            phrase += f" (closed automatically{when})"
        return phrase
    if action == "problem_reason_changed":
        return (
            "Problem reason changed" if data.get("problem_reason_id") else "Problem reason cleared"
        )
    if action == "updated":
        parts = []
        if "priority" in data.get("fields", ()):
            parts.append(f"priority {PRIORITY.get(data.get('priority'), '').lower()}")
        if "category_id" in data.get("fields", ()):
            parts.append("category changed")
        return "Changed " + " and ".join(parts) if parts else "Details changed"
    if action == "complaint_marked":
        return "Marked as a complaint" + (" (by its category)" if data.get("by_category") else "")
    if action == "complaint_unmarked":
        return "No longer a complaint"
    if action == "complaint_decided":
        return f"Complaint decision: {DECISION.get(data.get('decision'), '').lower()}"
    if action == "complaint_updated":
        return "Complaint record updated"
    if action == "complaint_reviewed":
        return "Complaint reviewed"
    if action == "nonconformance_opened":
        return f"Nonconformance {data.get('number', '')} opened from this complaint"
    if action == "nonconformance_linked":
        return f"Linked to nonconformance {data.get('number', '')}"
    if action == "nonconformance_unlinked":
        return f"No longer linked to nonconformance {data.get('number', '')}"
    if action == "reply_withdrawn":
        return "A reply was withdrawn from client view"
    if action == "attachment_withdrawn":  # never the file's name
        return "A file was withdrawn"
    if action in ("link.attached", "link.removed"):
        verb = "added" if action == "link.attached" else "removed"
        kind = str(data.get("record_type") or "record").replace("_", " ")
        if data.get("is_person"):  # never a label or key: the word for the kind only
            return f"{kind.capitalize()} link {verb}"
        return f"Link {verb}: {kind}"
    return action.replace("_", " ").replace(".", " ").capitalize()


def _clock_changes(event, request):
    """Show the recorded service calendar and what changed when remaining work moved."""
    old, new = event.before.get("clock"), event.after.get("clock")
    if not new:
        return

    def calendar(clock):
        if not clock:
            return "No target"
        zone = clock.get("timezone")
        return clock["calendar_name"] + (f" ({zone})" if zone else "")

    if calendar(old) != calendar(new):
        yield "Service calendar", calendar(old), calendar(new)
    old = old or {}
    for key, label in (
        ("first_response_due_at", "First response due"),
        ("resolution_due_at", "Resolution due"),
        ("paused_since", "Paused since"),
    ):
        start, end = old.get(key), new.get(key)
        if start != end:
            zone = reader_zone(request)
            yield (
                label,
                display_time(datetime.fromisoformat(start), zone) if start else "None",
                display_time(datetime.fromisoformat(end), zone) if end else "None",
            )
    if old.get("paused_seconds", 0) != new["paused_seconds"]:
        yield "Seconds paused", str(old.get("paused_seconds", 0)), str(new["paused_seconds"])


def audit_changes(events, *, request):
    """Display only recorded, operational changes on the supervisor's ticket history.

    Audit snapshots also contain free text and references to linked records with separate
    permissions. Never render the raw snapshots, even for supervisors.
    """
    events = list(events)
    fields_by_action = {
        "request.rule_applied": ("rule_revision_id", "team_id", "priority"),
        "request.assigned": ("team_id", "assignee_id", "placement_revision_id"),
        "request.country_corrected": ("country", "region_id"),
        "request.updated": ("category_id", "priority"),
        "request.status_changed": ("status",),
        "request.fulfilment_changed": ("fulfilment",),
        "request.complaint_marked": ("is_complaint",),
        "request.complaint_unmarked": ("is_complaint",),
        "complaint.decided": ("decision",),
        "complaint.reviewed": ("reviewed_by",),
    }
    values = {}
    for event in events:
        for key in fields_by_action.get(event.action, ()):
            values.setdefault(key, set()).update(
                data[key] for data in (event.before, event.after) if data.get(key) is not None
            )

    def names(model, key):
        return {obj.pk: str(obj) for obj in model.objects.filter(pk__in=values.get(key, ()))}

    user_ids = values.get("assignee_id", set()) | values.get("reviewed_by", set())
    people = {
        user.pk: _name(user) for user in User.objects.filter(pk__in=user_ids, client__isnull=True)
    }
    rules = _rule_names(
        values.get("rule_revision_id", set()) | values.get("placement_revision_id", set())
    )
    labels = {
        "rule_revision_id": ("Ticket rule", rules),
        "team_id": ("Team", names(Team, "team_id")),
        "country": ("Country", COUNTRY),
        "region_id": ("Region", {None: "No region", **names(Region, "region_id")}),
        "assignee_id": ("Assigned to", {None: "Nobody assigned", **people}),
        "category_id": ("Category", names(RequestCategory, "category_id")),
        "priority": ("Priority", PRIORITY),
        "status": ("Status", STATUS),
        "fulfilment": ("Fulfilment", FULFILMENT),
        "is_complaint": ("Complaint", {True: "Yes", False: "No"}),
        "decision": ("Investigation decision", {"": "No decision", **DECISION}),
        "reviewed_by": ("Independent reviewer", {None: "No reviewer", **people}),
    }
    for event in events:
        event.changes = []
        event.placement_exception = ""
        if event.action == "request.pickup_changed":
            event.changes.append(
                ("Pickup outcome", PICKUP[event.after["old"]], PICKUP[event.after["new"]])
            )
        if event.action == "request.pickup_missed":
            event.changes.append(
                ("Pickup notices", "Not queued", str(event.after["recipient_count"]))
            )
        if event.action == "request.problem_reason_changed":
            before, after = (
                state["problem_reason_name"] or "No problem reason"
                for state in (event.before, event.after)
            )
            event.changes.append(("Problem reason", before, after))
        if event.action == "request.tags_changed":
            before, after = (
                ", ".join(tag["name"] for tag in state["tags"]) or "No tags"
                for state in (event.before, event.after)
            )
            event.changes.append(("Tags", before, after))
        if event.action == "request.laboratory_transferred":
            # Use the names recorded on the day, even after a laboratory is renamed.
            event.changes.append(
                (
                    "Performing laboratory",
                    event.before["laboratory_name"],
                    event.after["laboratory_name"],
                )
            )
            event.changes.extend(_clock_changes(event, request))
        for key in fields_by_action.get(event.action, ()):
            if key not in event.after or event.before.get(key) == event.after[key]:
                continue
            if key == "placement_revision_id":
                event.placement_exception = f"Exception to {rules[event.after[key]]}"
                continue
            name, options = labels[key]
            before = (
                options.get(event.before[key], "Unavailable")
                if key in event.before
                else "Not recorded"
            )
            event.changes.append((name, before, options.get(event.after[key], "Unavailable")))
    return events
