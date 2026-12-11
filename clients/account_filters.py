"""Account ownership on the organization and ticket lists."""

from datetime import datetime, time

from django import forms
from django.db.models import F, Q

from accounts import grant_ends
from core.forms import StaffChoiceField
from core.lookups import RemoteSelect, role_holders

from .models import PortalAccess


class AccountOwnerFilter(forms.Form):
    account_owner = forms.ChoiceField(
        required=False, choices=[("", "Anyone"), ("me", "Me")], label="Account owner"
    )
    owner_person = StaffChoiceField(
        required=False,
        queryset=role_holders(),
        widget=RemoteSelect("role-holders"),
        label="Named account owner",
        empty_label="Any person",
    )


def filter_owner(queryset, cleaned, user, prefix=""):
    """Both filters narrow the list. A saved 'Me' is always the person opening it.
    On the organization list Status is independent. The ticket list limits owner
    filters to active organizations, just like the account owner's dashboard."""
    if cleaned.get("account_owner") == "me":
        queryset = queryset.filter(**{f"{prefix}account_owner": user})
    if person := cleaned.get("owner_person"):
        queryset = queryset.filter(**{f"{prefix}account_owner": person})
    if prefix and (cleaned.get("account_owner") or cleaned.get("owner_person")):
        queryset = queryset.filter(**{f"{prefix}is_active": True})
    return queryset


def ending_before(day):
    """Current grants with a last day strictly before the given laboratory date.
    A grant ending at the first instant of the day has its last day the day before."""
    cutoff = datetime.combine(day, time.min, tzinfo=grant_ends.zone())
    return PortalAccess.objects.filter(
        grant_ends.in_force(),
        Q(whole_organization=True) | Q(sites__isnull=False),
        ends_at__lte=cutoff,
        user__is_active=True,
        client_id=F("user__client_id"),
    )
