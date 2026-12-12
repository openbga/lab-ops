"""The same unrestricted staff manage both registers and their notice references."""

from django.core.exceptions import PermissionDenied
from django.db.models import Exists

from client_notices import selectors as client_notices
from core.models import LabModule
from core.modules import require_enabled

from .models import Disruption, Exercise

MODULE = "continuity"


def _enabled():
    return Exists(LabModule.objects.filter(key=MODULE, is_enabled=True))


def managers(actor):
    return client_notices.managers(actor).filter(_enabled())


def can_manage(actor):
    return managers(actor).exists()


def require_manager(actor):
    require_enabled(MODULE)
    current = managers(actor).first()
    if current is None:
        raise PermissionDenied
    return current


def disruptions(actor):
    return Disruption.objects.filter(Exists(managers(actor)))


def exercises(actor):
    return Exercise.objects.filter(Exists(managers(actor)))


def notices(actor):
    """A posting remains a valid historical reference after expiry or withdrawal."""
    return client_notices.staff_notices(actor).filter(_enabled()).order_by("title", "pk")
