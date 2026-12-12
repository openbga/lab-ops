"""Reviews cover the whole deployment. An assignment grants access to that action alone."""

from django.core.exceptions import PermissionDenied
from django.db.models import Exists, Q

from accounts.directory import human_accounts
from accounts.models import User
from accounts.roles import ROLES
from core.models import LabModule
from core.modules import require_enabled
from region_access.scope import unrestricted_regions

from .models import Action, Review

MODULE = "management_reviews"


def _people(roles):
    return human_accounts(
        User.objects.filter(is_active=True, client=None, groups__name__in=roles)
    ).distinct()


def owners():
    return _people(ROLES).order_by("username")


def _managers(user):
    if getattr(user, "pk", None) is None:
        return User.objects.none()
    return _people(("admin", "supervisor")).filter(unrestricted_regions(user), pk=user.pk)


def _enabled():
    return Exists(LabModule.objects.filter(key=MODULE, is_enabled=True))


def can_manage(user):
    return _managers(user).filter(_enabled()).exists()


def require_manager(user):
    require_enabled(MODULE)
    actor = _managers(user).first()
    if actor is None:
        raise PermissionDenied(
            "Management reviews require a supervisor with access to every region."
        )
    return actor


def staff(user):
    require_enabled(MODULE)
    actor = owners().filter(pk=getattr(user, "pk", None)).first()
    if actor is None:
        raise PermissionDenied
    return actor


def visible_reviews(user):
    actor = require_manager(user)
    # Recheck at evaluation in case an access change followed construction of the queryset.
    return Review.objects.filter(_enabled(), Exists(_managers(actor)))


def scoped_actions(actor):
    """For Due and the action register. Check the module and current access in the query."""
    assigned = Q(owner_id=actor.pk) & Exists(owners().filter(pk=actor.pk))
    return Action.objects.filter(_enabled(), assigned | Exists(_managers(actor)))


def visible_actions(user):
    return scoped_actions(staff(user))
