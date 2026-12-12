"""Ticket links and the history that can identify the other ticket."""


def duplicate_links(ticket, ordinary):
    """Only use the reader's ordinary scope, even when the page allows emergency access."""
    if ticket.client_id is None:
        return None, {}
    visible = ordinary.filter(client_id=ticket.client_id).only("number", "status")
    if ticket.duplicate_of_id:
        return visible.filter(pk=ticket.duplicate_of_id).first(), {}
    duplicates = visible.filter(duplicate_of=ticket).order_by("pk")
    return None, {item.pk: item for item in duplicates}


def visible_entries(entries, duplicates):
    """Hide timeline links to duplicates outside the reader's ordinary scope."""
    return [
        entry
        for entry in entries
        if entry.event_action != "duplicate_linked"
        or entry.event_data.get("duplicate_id") in duplicates
    ]


def visible_history(events, continuing, duplicates):
    """A reason can name either ticket. Require access to both before showing it."""
    for event in events:
        if event.action == "request.duplicate_linked":
            if event.after.get("duplicate_id") not in duplicates:
                continue
        if event.action == "request.status_changed" and "duplicate_of_id" in event.after:
            if continuing is None or continuing.pk != event.after["duplicate_of_id"]:
                continue
        yield event
