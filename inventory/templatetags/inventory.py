from django import template
from django.utils.translation import gettext as _

register = template.Library()


@register.filter
def amount(value):
    """Show exact quantities without trailing fractional zeros."""
    if value is None:
        return "—"
    whole, _, fraction = format(value, "f").partition(".")
    return f"{whole}.{fraction.rstrip('0')}".rstrip(".")


@register.filter
def item_changes(edit):
    changes = []
    if edit.previous_name != edit.name:
        changes.append((_("Name"), edit.previous_name, edit.name))
    if edit.previous_minimum != edit.minimum:
        changes.append((_("Minimum"), amount(edit.previous_minimum), amount(edit.minimum)))
    return changes


@register.filter
def lot_changes(edit):
    changes = []
    if edit.previous_location != edit.location:
        changes.append((_("Storage location"), edit.previous_location, edit.location))
    if edit.previous_expires_on != edit.expires_on:
        changes.append(
            (_("Expiry date"), str(edit.previous_expires_on or "—"), str(edit.expires_on or "—"))
        )
    return changes
