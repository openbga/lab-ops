"""The supervisor role includes administrators. Machine identities cannot attend or review."""

from django.core.exceptions import PermissionDenied

from accounts.models import User
from accounts.roles import has_role, require_staff
from core.modules import require_enabled

MODULE = "training"


def may_manage(user):
    return has_role(user, "supervisor") and not user.is_machine


def reader(user, *, manager=False):
    require_enabled(MODULE)
    current = User.objects.filter(pk=user.pk, is_machine=False).first()
    if current is None or (manager and not may_manage(current)):
        raise PermissionDenied
    require_staff(current)
    return current
