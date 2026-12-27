"""Role defaults for staff favorites. Navigation applies each person's current access."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from accounts.acting import hold_actor
from accounts.roles import ROLES, expand_roles, held_roles

from .audit import record_event
from .models import Lab

ACTION = "lab.menu_defaults_changed"
DEFAULTS = {
    "admin": ["dashboard", "requests", "clients"],
    "supervisor": ["dashboard", "requests", "desk-reports"],
    "client_services": ["dashboard", "requests", "clients"],
    "account_manager": ["dashboard", "clients", "due"],
    "technical": ["dashboard", "requests", "my-tasks"],
}
NOT_READY = _("Set up the laboratory before saving menu defaults.")
STALE = _("Menu defaults changed. Compare your choices with the current defaults and save again.")
INVALID = _("Choose each destination once from the list for this role.")


def destinations(role):
    """Static labels only. Deployment-owner links have no staff role and are never offered."""
    from .templatetags.navigation import STAFF_MENU_ROLES, STAFF_NAV

    roles = expand_roles([role])
    return {
        item.key: item.label for item in STAFF_NAV if roles.intersection(STAFF_MENU_ROLES[item.key])
    }


def for_roles(roles, overrides):
    """Combine in role order, using only admin's choices for an administrator.

    A missing role inherits its defaults. An empty list deliberately adds nothing.
    """
    roles = set(roles)
    if "admin" in roles:
        roles = {"admin"}
    result = {}
    for role in ROLES:
        if role not in roles:
            continue
        keys = overrides.get(role) if isinstance(overrides, dict) else None
        if not isinstance(keys, list):
            keys = DEFAULTS[role]
        allowed = destinations(role)
        for key in keys:
            if isinstance(key, str) and key in allowed:
                result[key] = None
    return list(result)


def _validate(choices):
    if not isinstance(choices, dict) or set(choices) != set(ROLES):
        raise ValidationError(_("Review the favorites for each role."))
    errors = {}
    for role, keys in choices.items():
        allowed = destinations(role)
        if (
            not isinstance(keys, list)
            or any(not isinstance(key, str) or key not in allowed for key in keys)
            or len(keys) != len(set(keys))
        ):
            errors[role] = INVALID
    if errors:
        raise ValidationError(errors)


@transaction.atomic
def save_settings(*, actor, choices, expected_revision, reason):
    """Save one coherent set of defaults and record the roles that actually changed."""
    account = hold_actor(actor)
    if account is None or "admin" not in held_roles(account):
        raise PermissionDenied
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
        raise ValidationError({"reason": _("Give a reason of at most 2000 characters.")})
    _validate(choices)
    lab = Lab.objects.select_for_update().filter(pk=1).first()
    if lab is None:
        raise ValidationError(NOT_READY)
    if type(expected_revision) is not int or lab.menu_revision != expected_revision:
        raise ValidationError(STALE)

    current = {role: for_roles([role], lab.menu_defaults) for role in ROLES}
    changed = [role for role in ROLES if choices[role] != current[role]]
    if not changed:
        return lab, False
    before = {
        "menu_defaults": {role: current[role] for role in changed},
        "menu_revision": lab.menu_revision,
    }
    lab.menu_defaults = {role: choices[role] for role in ROLES if choices[role] != DEFAULTS[role]}
    lab.menu_revision += 1
    lab.save(update_fields=["menu_defaults", "menu_revision"])
    record_event(
        actor=account,
        action=ACTION,
        obj=lab,
        before=before,
        after={
            "menu_defaults": {role: choices[role] for role in changed},
            "menu_revision": lab.menu_revision,
        },
        reason=reason.strip(),
    )
    return lab, True
