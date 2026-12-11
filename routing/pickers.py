"""Shared value controls for a condition and a trial ticket."""

from django import forms

from accounts.roles import require_role
from core.lookups import (
    Lookup,
    RemoteSelect,
    RemoteSelectMultiple,
    register,
    role_holders,
)

from .fields import active_clients, active_sites


def _sites(request):
    require_role(request.user, "admin")
    return active_sites(active_clients(request.user)).select_related("client")


def _assignees(request):
    require_role(request.user, "admin")
    return role_holders().filter(team_memberships__team__is_active=True)


register(
    Lookup(
        "rule-sites",
        _sites,
        ("name", "code", "client__name"),
        ("client__name", "name", "pk"),
        label=lambda site: f"{site.client.name} · {site.name}",
    )
)
register(
    Lookup(
        "rule-assignees",
        _assignees,
        ("username", "first_name", "last_name"),
        ("username", "pk"),
        label=lambda person: person.username,
    )
)


def value_field(request, key, field, *, label, multiple, required):
    """The same picker for a sample and a comparison. A number stays a decimal string."""
    common = {"label": label, "required": required}
    if field.kind == "number":
        return forms.CharField(widget=forms.NumberInput, validators=[field.parse], **common)
    key = key.split(".")[-1]
    if key in ("client", "client_parent", "assignee", "site"):
        if key == "site":
            name, qs = "rule-sites", _sites(request)
        elif key == "assignee":
            name, qs = "rule-assignees", _assignees(request)
        else:
            name, qs = "active-clients", active_clients(request.user)
        if multiple:
            picker = forms.ModelMultipleChoiceField(
                queryset=qs,
                widget=RemoteSelectMultiple(name),
                error_messages={
                    "invalid_choice": "Choose an available value.",
                    "invalid_pk_value": "Choose an available value.",
                },
                **common,
            )
        else:
            picker = forms.ModelChoiceField(
                queryset=qs, widget=RemoteSelect(name), empty_label="Choose…", **common
            )
        if key == "site":
            picker.label_from_instance = lambda site: f"{site.client.name} · {site.name}"
        return picker
    if multiple:
        return forms.MultipleChoiceField(choices=field.choices, **common)
    return forms.ChoiceField(choices=[("", "Choose…"), *field.choices], **common)


def value_codes(value):
    """Convert validated remote choices back to the same codes as inline choices."""
    if hasattr(value, "model"):
        return [str(obj.pk) for obj in value]
    if hasattr(value, "pk"):
        return str(value.pk)
    return value
