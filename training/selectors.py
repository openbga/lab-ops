"""Supervisors read the register. Staff read their own training and signed readings."""

from dataclasses import dataclass
from datetime import date

from django.core.exceptions import PermissionDenied
from django.db.models import BigIntegerField, Case, CharField, Exists, F, OuterRef, Q, Value, When
from django.db.models.functions import Concat
from django.http import Http404

from accounts.models import User
from accounts.roles import ROLES
from core.modules import is_enabled
from documents.models import ReadingRequest, Version, VersionState
from documents.reading import acknowledgement_intact
from documents.selectors import in_effect
from documents.services import approvable_types, day_of, laboratory_today

from .competence.models import AssessmentRecord, AuthorizationRecord
from .models import Attendance, TrainingRevision
from .policies import may_manage, reader


def _accounts():
    return User.objects.order_by("last_name", "first_name", "username")


ACTIVE = Q(is_active=True, client__isnull=True, is_machine=False, groups__name__in=ROLES)


def staff(user, *, revision=None):
    reader(user, manager=True)
    eligible = ACTIVE
    if revision is not None:
        eligible |= Q(pk__in=revision.attendees.values("person_id"))
    return _accounts().filter(eligible).distinct()


def people(user):
    from .personnel.selectors import historical_people

    current = reader(user)
    if not may_manage(current):
        return _accounts().filter(pk=current.pk)
    eligible = (
        ACTIVE
        | historical_people(current)
        | Exists(Attendance.objects.filter(person=OuterRef("pk")))
        | Exists(AssessmentRecord.objects.filter(person=OuterRef("pk")))
        | Exists(AuthorizationRecord.objects.filter(person=OuterRef("pk")))
    )
    if is_enabled("documents"):
        eligible |= Exists(
            ReadingRequest.objects.filter(person=OuterRef("pk"), sign_off__isnull=False)
        )
    return _accounts().filter(eligible).distinct()


def versions(user):
    reader(user, manager=True)
    if not is_enabled("documents"):
        return Version.objects.none()
    return (
        Version.objects.select_related("document")
        .filter(state=VersionState.APPROVED, effective_from__lte=laboratory_today())
        .order_by("document__number", "-effective_from", "-pk")
    )


def _with_documents(items, *, manager=True, user=None):
    # Do not even join the documents tables when their switch is off.
    hidden = Case(
        When(version__isnull=True, then=Value("")),
        default=Value("Controlled document"),
    )
    if not is_enabled("documents"):
        return items.annotate(document_id=Value(None, BigIntegerField()), document_label=hidden)
    visible = Q(version__isnull=False)
    if not manager:
        visible &= Q(version__in=in_effect(laboratory_today())) | Q(
            version__document__doc_type__in=approvable_types(user)
        )
    label = Concat(
        "version__document__number",
        Value(" · version "),
        "version__label",
        output_field=CharField(),
    )
    return items.annotate(
        document_id=Case(When(visible, then=F("version__document_id"))),
        document_label=Case(When(visible, then=label), default=hidden),
    )


def _latest():
    later = TrainingRevision.objects.filter(
        record_id=OuterRef("record_id"), number__gt=OuterRef("number")
    )
    return TrainingRevision.objects.filter(~Exists(later)).order_by("-completed_on", "-record_id")


def records(user):
    reader(user, manager=True)
    return _with_documents(_latest().select_related("review").prefetch_related("attendees"))


def revisions(user, record_id):
    reader(user, manager=True)
    items = TrainingRevision.objects.filter(record_id=record_id).order_by("-number")
    return _with_documents(items.select_related("review").prefetch_related("attendees"))


@dataclass(frozen=True)
class HistoryItem:
    day: date
    kind: str
    title: str
    status: str
    document_id: int | None
    method: str = ""
    trainer: str = ""
    next_on: date | None = None
    record_id: int | None = None


def person_history(user, person_id):
    current = reader(user)
    manager = may_manage(current)
    if not manager and current.pk != person_id:
        raise PermissionDenied
    if not people(current).filter(pk=person_id).exists():
        raise Http404
    items = (
        _latest().filter(attendees__person_id=person_id).annotate(reviewed=Q(review__isnull=False))
    )
    rows = [
        HistoryItem(
            day=item.completed_on,
            kind="Training",
            title=" · ".join(filter(None, [item.topic, item.document_label])),
            status="Reviewed" if item.reviewed else "Awaiting review",
            method=item.method,
            trainer=item.trainer,
            next_on=item.next_on,
            record_id=item.record_id if manager else None,
            document_id=item.document_id,
        )
        for item in _with_documents(items, manager=manager, user=current)
    ]
    if is_enabled("documents"):
        # The person's own acknowledged requests include retired versions, as on To read.
        readings = (
            ReadingRequest.objects.filter(person_id=person_id, sign_off__isnull=False)
            .select_related("version__document", "sign_off")
            .order_by("-acknowledged_at", "-pk")
        )
        for request in readings:
            version = request.version
            rows.append(
                HistoryItem(
                    day=day_of(request.acknowledged_at),
                    kind="Acknowledgement",
                    title=(
                        f"{version.document.number} · version {version.label}"
                        f" · {version.document.title}"
                    ),
                    status="Acknowledged" if acknowledgement_intact(request) else "Check signature",
                    document_id=version.document_id,
                )
            )
    return sorted(rows, key=lambda row: row.day, reverse=True)
