"""Current change plans and evidence choices for the laboratory's managers."""

from django.core.exceptions import PermissionDenied
from django.db.models import Exists, OuterRef, Q, Subquery

from accounts.directory import human_accounts
from accounts.models import User
from core.models import LabModule
from core.modules import require_enabled
from documents.models import Document
from documents.selectors import in_effect
from documents.services import MODULE, laboratory_today
from training.selectors import _latest

from .models import ChangePlan, ChangeRecord


def managers():
    return (
        human_accounts(User.objects.all())
        .filter(is_active=True, client=None, groups__name__in=("supervisor", "admin"))
        .distinct()
        .order_by("last_name", "first_name", "username")
    )


def require_manager(actor):
    require_enabled(MODULE)
    current = managers().filter(pk=getattr(actor, "pk", None)).first()
    if current is None:
        raise PermissionDenied("Only supervisors and administrators can manage changes.")
    return current


def _enabled(key):
    return Exists(LabModule.objects.filter(key=key, is_enabled=True))


def _scope(actor):
    # Recheck both gates when a previously constructed queryset actually runs.
    current = require_manager(actor)
    return Exists(managers().filter(pk=current.pk)) & _enabled(MODULE)


def records(actor):
    latest = ChangePlan.objects.filter(record_id=OuterRef("pk")).order_by("-number")
    return ChangeRecord.objects.filter(_scope(actor)).annotate(
        **{
            field: Subquery(latest.values(field)[:1])
            for field in ("title", "approver_id", "effective_on", "deviation")
        }
    )


def current_plan(change):
    """For an authorized record in the caller's reading or write transaction."""
    return change.plans.select_related("approver", "created_by").order_by("-number").first()


def documents(actor):
    return Document.objects.filter(
        _scope(actor), Q(retired_on=None) | Q(retired_on__gt=laboratory_today())
    )


def versions(actor):
    today = laboratory_today()
    return in_effect(today).filter(
        _scope(actor), Q(document__retired_on=None) | Q(document__retired_on__gt=today)
    )


def sessions(actor):
    return _latest().filter(
        _scope(actor), _enabled("training"), completed_on__lte=laboratory_today()
    )
