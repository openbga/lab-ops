"""Supervisors see all histories. Other staff see only their own."""

from django.db.models import Exists, OuterRef

from training.policies import may_manage, reader

from .models import Assessment, Authorization


def _visible(user, model):
    current = reader(user)
    items = model.objects.select_related("record__person")
    if model is Authorization:
        items = items.select_related("withdrawal")
    return items if may_manage(current) else items.filter(record__person=current)


def _latest(user, model):
    later = model.objects.filter(record_id=OuterRef("record_id"), number__gt=OuterRef("number"))
    return _visible(user, model).filter(~Exists(later))


def assessments(user):
    return _latest(user, Assessment).order_by("-assessed_on", "-record_id")


def authorizations(user):
    return _latest(user, Authorization).order_by("-granted_on", "-record_id")


def assessment_history(user, record_id):
    return (
        _visible(user, Assessment)
        .filter(record_id=record_id)
        .prefetch_related("elements")
        .order_by("-number")
    )


def authorization_history(user, record_id):
    return _visible(user, Authorization).filter(record_id=record_id).order_by("-number")
