"""Privacy work always needs ordinary ticket scope and explicit patient information access."""

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.acting import hold_actor
from accounts.roles import ROLES, has_capability, has_role, require_capability, require_role
from core import modules
from desk.services import current_staff, locked_staff_request

from .models import RequestKind

CAPABILITY = "view_patient_information"


def can_work(user):
    return has_role(user, *ROLES) and has_capability(user, CAPABILITY)


def can_configure(user):
    return has_role(user, "admin")


def require_setup_reader(user):
    modules.require_enabled("privacy")
    if not getattr(user, "is_authenticated", False):
        raise PermissionDenied
    current = current_staff(user)
    if not can_configure(current):
        require_capability(current, CAPABILITY)
    return current


def require_admin(user):
    current = require_setup_reader(user)
    require_role(current, "admin")
    return current


def require_worker(user):
    modules.require_enabled("privacy")
    if not getattr(user, "is_authenticated", False):
        raise PermissionDenied
    current = current_staff(user)
    require_capability(current, CAPABILITY)
    return current


def lock_worker(actor):
    """Before any other lock, in the caller's transaction."""
    current = hold_actor(actor)
    modules.lock_enabled("privacy")
    if current is None or not can_work(current):
        raise PermissionDenied("Privacy records require staff access to patient information.")
    return current


def lock_ticket(actor, ticket_id, expected_revision):
    ticket, current = locked_staff_request(lock_worker(actor), ticket_id)
    require_capability(current, CAPABILITY)
    if ticket.revision != expected_revision:
        raise ValidationError("This ticket changed. Reload the page and try again.")
    return ticket, current


def request_kind(ticket):
    """An installation may already have categories with the same names or keys."""
    category = ticket.category
    if (
        category.preset == "privacy"
        and category.is_restricted
        and not category.client_may_raise
        and category.parent_id
        and category.parent.preset == "privacy"
        and category.parent.key == "privacy-requests"
        and category.key.startswith("privacy-")
    ):
        kind = category.key.removeprefix("privacy-")
        if kind in RequestKind.values:
            return kind
    return ""
