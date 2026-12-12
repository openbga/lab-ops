"""Personnel records have narrower access than the training register."""

from django.core.exceptions import PermissionDenied
from django.db.models import Exists, OuterRef, Q
from django.http import Http404

from accounts.directory import human_accounts
from accounts.models import User
from accounts.roles import roles_and_capabilities
from core.models import LabModule
from core.modules import is_enabled
from documents.models import DocumentType, Version
from documents.selectors import in_effect
from documents.services import approvable_types, laboratory_today, may_manage
from training.declarations.models import DeclarationAssignment
from training.policies import MODULE, reader
from training.selectors import ACTIVE, people

from .models import Credential, PersonnelFile


def supervisors():
    return (
        human_accounts(User.objects.all())
        .filter(
            is_active=True,
            client__isnull=True,
            groups__name__in=["admin", "supervisor"],
        )
        .distinct()
        .order_by("last_name", "first_name", "username")
    )


def active_staff():
    return human_accounts(User.objects.filter(ACTIVE))


def _staff(actor):
    return (
        active_staff()
        .filter(pk=actor.pk)
        .filter(Exists(LabModule.objects.filter(key=MODULE, is_enabled=True)))
    )


def admin_scope(actor):
    """Keep the administrative role and Training switch live in a containing query."""
    return _staff(actor).filter(groups__name="admin")


def can_admin(actor):
    return admin_scope(actor).exists()


def personnel_scope(actor, field, *, manage=False):
    # Include the role, module and assignment in the query that returns the
    # records, including when a caller evaluates a queryset after a change.
    staff = _staff(actor)
    assigned = PersonnelFile.objects.filter(person_id=OuterRef(field), supervisor_id=actor.pk)
    allowed = Q(Exists(staff.filter(groups__name="admin"))) | (
        Exists(staff.filter(groups__name="supervisor")) & Exists(assigned)
    )
    if not manage:
        allowed |= Q(**{field: actor.pk}) & Exists(staff)
    return allowed


def historical_people(actor):
    """Keep former staff with personnel history in the right managers' People lists."""
    return personnel_scope(actor, "pk", manage=True) & (
        Exists(PersonnelFile.objects.filter(person_id=OuterRef("pk")))
        | Exists(Credential.objects.filter(person_id=OuterRef("pk")))
        | Exists(DeclarationAssignment.objects.filter(person_id=OuterRef("pk")))
    )


def can_view(actor, person):
    return User.objects.filter(personnel_scope(actor, "pk"), pk=person.pk).exists()


def can_manage(actor, person):
    return User.objects.filter(personnel_scope(actor, "pk", manage=True), pk=person.pk).exists()


def require_person(actor, person_id, *, manage=False):
    candidates = people(actor)
    if not User.objects.filter(personnel_scope(actor, "pk", manage=manage), pk=person_id).exists():
        raise PermissionDenied
    person = candidates.filter(pk=person_id).first()
    if person is None:
        raise Http404
    return person


def personnel_file(person):
    """Read the assignments for an already authorized person without loading documents."""
    return PersonnelFile.objects.select_related("supervisor").filter(person=person).first()


def audit_subjects(actor):
    """People whose personnel history the reviewer can read, including former staff."""
    return User.objects.filter(personnel_scope(actor, "pk"))


def scoped_credentials(actor):
    """Due covers active staff only. The personnel record retains former staff's history."""
    return Credential.objects.filter(personnel_scope(actor, "person_id"), person__in=active_staff())


def visible_credentials(actor, person_id):
    require_person(actor, person_id)
    return (
        Credential.objects.filter(personnel_scope(actor, "person_id"), person_id=person_id)
        .select_related("evidence", "withdrawn_by")
        .defer("evidence__data")
        .order_by("-issued_on", "-pk")
    )


def _positions(items):
    return (
        items.filter(Exists(LabModule.objects.filter(key="documents", is_enabled=True)))
        .exclude(document__doc_type=DocumentType.CLIENT_INSTRUCTION)
        .select_related("document")
        .order_by("document__number", "-effective_from", "-pk")
    )


def versions(actor, person):
    """Only currently effective staff documents may be assigned."""
    require_person(actor, person.pk, manage=True)
    if not is_enabled("documents"):
        return Version.objects.none()
    return _positions(in_effect(laboratory_today()))


def readable_positions(actor):
    """For current links and history use the reader's full document version scope."""
    current = reader(actor)
    if not is_enabled("documents"):
        return Version.objects.none()
    items = Version.objects.all()
    if not may_manage(current):
        _, capabilities = roles_and_capabilities(current)
        items = items.filter(
            Q(pk__in=in_effect(laboratory_today()))
            | Q(document__doc_type__in=approvable_types(current, capabilities))
        )
    return _positions(items)


def readable_position(actor, version_id):
    return readable_positions(actor).filter(pk=version_id).first() if version_id else None
