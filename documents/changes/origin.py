"""Authorization and locking for change records opened from a CAPA action."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404

from core.modules import ModuleOff, lock_enabled, require_enabled
from nonconformance import capa_selectors
from nonconformance.capa_services import STALE
from nonconformance.models import CapaAction, CapaActionState

from . import selectors

CAPA_MODULE = capa_selectors.MODULE
NOT_OPEN = "Only an open action on a CAPA that is still active can start a change record."


def can_start(capa, action):
    """Whether this action is eligible to start a change, after access has been checked."""
    return action.capa_id == capa.pk and not capa.is_closed and action.state == CapaActionState.OPEN


def _readable_actions(actor):
    require_enabled(CAPA_MODULE)
    actor = selectors.require_manager(actor)
    return CapaAction.objects.filter(capa__in=capa_selectors.staff_capas(actor)).select_related(
        "capa"
    )


def origin_for(actor, capa_id, action_id, *, allow_ineligible=False):
    """Read an action for a new change, using its parent CAPA revision as the form's revision.

    A bound form can read a now-ineligible action to preserve input after the save is refused.
    """
    action = get_object_or_404(_readable_actions(actor), pk=action_id, capa_id=capa_id)
    if not allow_ineligible and not can_start(action.capa, action):
        raise ValidationError(NOT_OPEN)
    return action


def hold_origin(actor, origin, origin_revision):
    """Read and hold both rows for a save. The caller holds the acting account and documents
    module switch. Use the same CAPA-before-action order as the CAPA services.
    """
    lock_enabled(CAPA_MODULE)
    actor = selectors.require_manager(actor)
    capa = capa_selectors.staff_capas(actor).select_for_update().filter(pk=origin.capa_id).first()
    if capa is None:
        raise Http404("No such CAPA.")
    action = CapaAction.objects.select_for_update().filter(pk=origin.pk, capa=capa).first()
    if action is None:
        raise Http404("No such action.")
    if type(origin_revision) is not int or capa.revision != origin_revision:
        raise ValidationError(STALE)
    if not can_start(capa, action):
        raise ValidationError(NOT_OPEN)
    action.capa = capa
    return action


def visible_origin(actor, action_id):
    """Read an existing origin link, even after the CAPA or action has closed."""
    if action_id is None:
        return None
    try:
        return _readable_actions(actor).filter(pk=action_id).first()
    except ModuleOff, PermissionDenied:
        return None


def records_for(actor, capa):
    """The changes opened from this CAPA, or None when change control is unavailable."""
    try:
        require_enabled(CAPA_MODULE)
        records = selectors.records(actor)
    except ModuleOff, PermissionDenied:
        return None
    return records.filter(origin__capa=capa).select_related("origin").order_by("pk")
