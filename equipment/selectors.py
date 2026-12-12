"""All active human staff read equipment. Management spans every region."""

from django.core.exceptions import PermissionDenied
from django.db.models import Exists, Q

from accounts.directory import human_accounts
from accounts.models import User
from accounts.roles import ROLES
from core.models import LabModule
from core.modules import require_enabled
from region_access.scope import unrestricted_regions

from .models import Asset

MODULE = "equipment"


def _enabled():
    return Exists(LabModule.objects.filter(key=MODULE, is_enabled=True))


def people(roles=ROLES):
    return (
        human_accounts(User.objects.filter(is_active=True, client=None, groups__name__in=roles))
        .distinct()
        .order_by("username")
    )


def _readers(actor):
    return people().filter(_enabled(), pk=getattr(actor, "pk", None))


def can_read(actor):
    return _readers(actor).exists()


def staff(actor):
    require_enabled(MODULE)
    current = _readers(actor).first()
    if current is None:
        raise PermissionDenied
    return current


def _managers(actor):
    if getattr(actor, "pk", None) is None:
        return User.objects.none()
    return people(("admin", "supervisor")).filter(
        _enabled(), unrestricted_regions(actor), pk=actor.pk
    )


def can_manage(actor):
    return _managers(actor).exists()


def assets(actor):
    """Include current scope in the query, including for Due and history."""
    return Asset.objects.filter(Exists(_readers(actor)))


def can_record(actor, asset):
    return (
        assets(actor)
        .filter(
            Exists(_managers(actor)) | Q(custodian_id=getattr(actor, "pk", None)),
            pk=asset.pk,
            retired_at=None,
        )
        .exists()
    )
