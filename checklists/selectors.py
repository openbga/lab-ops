"""A schedule is managed across regions. Each assignment opens just its runs."""

from django.core.exceptions import PermissionDenied
from django.db.models import Exists, Q

from accounts.directory import human_accounts
from accounts.models import User
from accounts.roles import ROLES
from core.models import LabModule
from core.modules import ModuleOff, require_enabled
from documents.models import Document
from documents.selectors import staff_documents
from region_access.scope import unrestricted_regions
from teams.models import Team

from .models import ChecklistRun, ChecklistTemplate, ItemResult

MODULE = "checklists"


def _people(roles):
    return (
        human_accounts(User.objects.filter(is_active=True, client=None, groups__name__in=roles))
        .distinct()
        .order_by("username")
    )


def people():
    return _people(ROLES)


def teams():
    return Team.objects.filter(is_active=True)


def _enabled(key=MODULE):
    return Exists(LabModule.objects.filter(key=key, is_enabled=True))


def _managers(actor):
    if getattr(actor, "pk", None) is None:
        return User.objects.none()
    return _people(("admin", "supervisor")).filter(unrestricted_regions(actor), pk=actor.pk)


def can_manage(actor):
    return _managers(actor).filter(_enabled()).exists()


def require_manager(actor):
    require_enabled(MODULE)
    current = _managers(actor).first()
    if current is None:
        raise PermissionDenied
    return current


def staff(actor):
    require_enabled(MODULE)
    current = people().filter(pk=getattr(actor, "pk", None)).first()
    if current is None:
        raise PermissionDenied
    return current


def documents(actor):
    """Use the document module's own scope for choices and existing references."""
    actor = staff(actor)
    try:
        choices = staff_documents(actor)
    except ModuleOff:
        return Document.objects.none()
    return choices.filter(_enabled(), _enabled("documents"), Exists(people().filter(pk=actor.pk)))


def templates(actor):
    actor = require_manager(actor)
    return ChecklistTemplate.objects.filter(_enabled(), Exists(_managers(actor)))


def runs(actor):
    """Evaluate scope in the query, including when used for Due and pending reminders."""
    if getattr(actor, "pk", None) is None:
        return ChecklistRun.objects.none()
    memberships = teams().filter(memberships__user_id=actor.pk)
    assigned = Q(template__person_id=actor.pk) | Q(template__team__in=memberships)
    return ChecklistRun.objects.filter(
        _enabled(),
        Exists(_managers(actor)) | (assigned & Exists(people().filter(pk=actor.pk))),
    )


def latest(run):
    rows = (
        ItemResult.objects.filter(run=run)
        .select_related("recorded_by")
        .order_by("position", "-pk")
        .distinct("position")
    )
    return {row.position: row for row in rows}
