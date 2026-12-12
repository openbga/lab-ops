"""Who may use the audit review workspace: an active staff account with a laboratory role that
holds the explicit capability "Can review access and audit records" (accounts.roles), directly or
through a group. No role implies it, the admin role and superuser status included, and a client
portal account never holds it. A grant to an account without a role opens nothing, as for the
patient-information capability."""

from django.core.exceptions import PermissionDenied

from accounts.roles import (
    CAPABILITIES,
    REVIEW_CAPABILITY,
    ROLES,
    has_capability,
    has_role,
    roles_and_capabilities,
)


def may_review(user):
    return has_role(user, *ROLES) and has_capability(user, REVIEW_CAPABILITY)


def require_reviewer(user):
    roles, capabilities = roles_and_capabilities(user)
    if not roles.intersection(ROLES):
        raise PermissionDenied("Your role does not permit this action.")
    if REVIEW_CAPABILITY not in capabilities:
        raise PermissionDenied(
            f"This needs an explicit permission: {CAPABILITIES[REVIEW_CAPABILITY]}."
        )
