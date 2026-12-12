"""Declarations share personnel access, including after an assignment stops."""

from training.personnel.selectors import active_staff, personnel_scope

from .models import DeclarationAssignment


def records(actor, *, manage=False):
    return DeclarationAssignment.objects.filter(personnel_scope(actor, "person_id", manage=manage))


def assignees(actor):
    return (
        active_staff()
        .filter(personnel_scope(actor, "pk", manage=True))
        .distinct()
        .order_by("last_name", "first_name", "username")
    )


def can_assign(actor):
    return assignees(actor).exists()


def can_review(actor, assignment):
    return records(actor, manage=True).filter(pk=assignment.pk).exclude(person=actor).exists()
