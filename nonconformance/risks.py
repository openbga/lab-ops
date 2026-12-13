"""The original risk and each review are permanent. Only the latest date is work."""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Case, Exists, F, OuterRef, Subquery, When
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404

from accounts.acting import acting_change, try_hold_access
from accounts.models import User
from core import history
from core.audit import record_event, snapshot
from core.lookups import role_holders
from core.models import LabModule
from core.modules import lock_enabled, require_enabled
from desk.permissions import is_supervisor
from jobs.locks import share_lock

from . import capa_selectors, services
from .models import CapaOrigin, ServiceRisk, ServiceRiskReview

FAMILY = "service-risk"
STALE = "This risk changed after you opened it. Reload it and read the latest review."
RETIRED = "This risk is retired. It cannot be reviewed again."
REVIEW_REFUSAL = "Only the owner or a supervisor can review this risk."


def scheduled_risks():
    """Apply to an authorized reading. A null date on a review means retirement."""
    latest = ServiceRiskReview.objects.filter(risk_id=OuterRef("pk"))
    return ServiceRisk.objects.annotate(
        revision=Coalesce(Subquery(latest.values("number")[:1]), 0) + 1,
        review_on=Case(
            When(Exists(latest), then=Subquery(latest.values("next_review_on")[:1])),
            default=F("first_review_on"),
        ),
    )


def current_staff(user):
    current = role_holders().filter(pk=getattr(user, "pk", None)).first()
    if current is None:
        raise PermissionDenied("Only active staff can access service risks.")
    return current


def staff_risks(user):
    require_enabled(services.MODULE)
    current = current_staff(user)
    return scheduled_risks().filter(
        Exists(role_holders().filter(pk=current.pk)),
        Exists(LabModule.objects.filter(key=services.MODULE, is_enabled=True)),
    )


def require_supervisor(user):
    if not is_supervisor(user):
        raise PermissionDenied("Only supervisors can register service risks.")


def can_review(user, risk):
    return risk.owner_id == user.pk or is_supervisor(user)


def preventive_capas(user):
    return capa_selectors.staff_capas(user).filter(origin=CapaOrigin.PREVENTIVE)


def _link(actor, capa):
    if capa is None:
        return None
    selected = (
        preventive_capas(actor).select_for_update().filter(pk=getattr(capa, "pk", None)).first()
    )
    if selected is None:
        raise ValidationError({"capa": "Choose an existing preventive CAPA."})
    return selected


@acting_change
@history.change
def register_risk(*, actor, description, action, owner, first_review_on, capa=None):
    lock_enabled(services.MODULE)
    actor = current_staff(actor)
    require_supervisor(actor)
    if type(first_review_on) is not date:
        raise ValidationError({"first_review_on": "Enter the review date."})
    owner_id = getattr(owner, "pk", None)
    if not try_hold_access([owner_id]):
        raise ValidationError({"owner": "Someone is editing this account. Try again."})
    share_lock(User, [owner_id])
    owner = role_holders().filter(pk=owner_id).first()
    if owner is None:
        raise ValidationError({"owner": "Choose an active staff member."})
    risk = ServiceRisk.objects.create(
        description=services._text(description, "description", "A risk", 240),
        action=services._text(action, "action", "An action"),
        owner=owner,
        first_review_on=first_review_on,
        capa=_link(actor, capa),
        created_by=actor,
    )
    history.track(FAMILY, risk, created=True)
    record_event(actor=actor, obj=risk, action="service_risk.registered", after=snapshot(risk))
    return scheduled_risks().get(pk=risk.pk)


@acting_change
@history.change
def review_risk(
    *, actor, risk, expected_revision, changes, decision, next_review_on=None, reason="", capa=None
):
    lock_enabled(services.MODULE)
    actor = current_staff(actor)
    # Read the latest review in a new statement *after* waiting for the parent.
    # Reviews append rows, so a lock query's snapshot could still show an older date.
    locked = get_object_or_404(ServiceRisk.objects.select_for_update(), pk=risk.pk)
    if not can_review(actor, locked):
        raise PermissionDenied(REVIEW_REFUSAL)
    risk = scheduled_risks().get(pk=locked.pk)
    if type(expected_revision) is not int or expected_revision != risk.revision:
        raise ValidationError(STALE)
    if not risk.review_on:
        raise ValidationError(RETIRED)
    changes = services._text(changes, "changes", "What changed")
    if decision == "retire":
        if next_review_on is not None:
            raise ValidationError({"next_review_on": "Leave the date empty to retire this risk."})
        reason = services._reason(reason)
    elif decision == "continue":
        if type(next_review_on) is not date:
            raise ValidationError({"next_review_on": "Enter the next review date."})
        if reason:
            raise ValidationError({"reason": "Give a retirement reason only when retiring a risk."})
    else:
        raise ValidationError({"decision": "Choose whether to continue or retire the risk."})

    history.track(FAMILY, risk)
    review = risk.reviews.create(
        number=risk.revision,
        changes=changes,
        next_review_on=next_review_on,
        reason=reason,
        capa=_link(actor, capa),
        reviewed_by=actor,
    )
    record_event(
        actor=actor,
        obj=risk,
        action="service_risk.retired" if reason else "service_risk.reviewed",
        before={"review_on": risk.review_on.isoformat()},
        after=snapshot(review),
        reason=reason or changes,
    )
    return scheduled_risks().get(pk=risk.pk)
