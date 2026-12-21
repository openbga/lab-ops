"""Format already authorized history for the record page and signing previews only."""

from dataclasses import replace
from datetime import datetime
from itertools import chain

from django import template
from django.utils.html import format_html
from django.utils.timezone import is_aware
from django.utils.translation import gettext as _

from accounts.models import User
from core.signoffs import name_of

register = template.Library()

# Only staff references from the history adapters. Other IDs can share the same numbers.
_PEOPLE = {
    "Added by", "Analyst", "Answered by", "Approver", "Asked by", "Assigned by",
    "Assigned person", "Assigned to", "Assignee", "Cancelled by", "Checked by",
    "Client told by", "Closed by", "Completed by", "Created by", "Custodian", "Decided by",
    "Director", "Effectiveness checked by", "Ended by", "Evaluated by", "Finished by",
    "Impact recorded by", "Lead auditor", "Manager", "Marked by", "Owner", "Person",
    "Plan author", "Raised by", "Recorded by", "Registered by", "Removed by", "Retired by",
    "Returned by", "Reviewed by", "Reviewer", "Staff", "Started by", "Stopped by",
    "Supervisor", "Uploaded by", "Verified by", "Withdrawn by",
}  # fmt: skip
# Most timestamp labels end in " at". These adapters also use shorter labels.
_TIMES = {
    "Acknowledged", "Added", "Answered", "Closed", "Completed", "Created", "Evaluated",
    "Registered", "Removed", "Reported", "Reviewed", "Started", "Stated independence", "Withdrawn",
}  # fmt: skip


def _person_label(field):
    # Older audit events stored the whole list as one field.
    if field == "Auditor IDs":
        return "Auditors"
    label = field.rpartition(" · ")[2]
    if label.endswith(" ID") and label[:-3] in _PEOPLE:
        return field.removesuffix(" ID")
    return None


def _names(changes):
    ids = {
        int(pk)
        for change in changes
        if _person_label(change.field)
        for value in (change.before, change.after)
        if value
        for pk in value.split(", ")
        if len(pk) <= 19 and pk.isascii() and pk.isdecimal() and 0 < int(pk) < 2**63
    }
    staff = User.objects.filter(pk__in=ids, client_id=None).only(
        "first_name", "last_name", "username"
    )
    return {str(user.pk): f"{name_of(user)} (#{user.pk})" for user in staff}


def _moment(value):
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    return moment if is_aware(moment) else value


def _display(change, names):
    label = change.field.rpartition(" · ")[2]
    person = _person_label(change.field) if names is not None else None

    def value(text):
        # A correction can clear a literal dash. Keep the two readings distinct
        # even when a screen reader skips punctuation.
        if text == "":
            return format_html(
                '<span aria-hidden="true">–</span><span class="visually-hidden">{}</span>',
                _("Empty field"),
            )
        if text and text.strip() == "–":
            return format_html('<span aria-hidden="true">{}</span> ({})', text, _("Entered dash"))
        if text is None or names is None:
            return text
        if person:
            return ", ".join(names.get(pk, pk) for pk in text.split(", "))
        if label.endswith(" at") or label in _TIMES:
            return _moment(text)
        return text

    return {
        "field": person or change.field,
        "before": value(change.before),
        "after": value(change.after),
    }


@register.simple_tag
def history_display(family, entries, current=(), comparison=None):
    """Resolve names once, only for values included in this particular reading."""
    # Ticket form labels and answers are supplied by users, even if they resemble staff fields.
    visible = chain(current, comparison or (), *(entry.changes for entry in entries))
    names = None if family == "ticket-form" else _names(visible)

    def display(changes):
        return tuple(_display(change, names) for change in changes)

    return {
        "current": display(current),
        "comparison": display(comparison or ()),
        "entries": [replace(entry, changes=display(entry.changes)) for entry in entries],
    }
