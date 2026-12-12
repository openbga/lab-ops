"""Document and training work, scheduled activity reviews, and certificate end dates."""

from django.db.models import (
    Case,
    DateField,
    Exists,
    ExpressionWrapper,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce, TruncDate
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from accounts.roles import REVIEW_CAPABILITY
from audit_review.models import Review, ReviewSchedule
from core import signing_policy
from core.lab_profile import PROFILE_ROLES, certificate_end_condition
from core.lab_profile_views import certificate_list_query
from documents import reading
from documents import selectors as documents
from documents.models import APPROVER_CAPABILITIES, Document, ReadingRequest, Version
from training import selectors as training
from training.competence.models import Assessment, AssessmentRecord
from training.declarations.selectors import records as declaration_records
from training.models import Attendance, TrainingRecord
from training.personnel.selectors import active_staff, scoped_credentials

from .common import Source, register_number


def sources(scope):
    supervisor = "supervisor" in scope.roles
    if scope.modules.get("documents"):
        types = {
            kind for kind, grant in APPROVER_CAPABILITIES.items() if grant in scope.capabilities
        }
        oversee = supervisor and (scope.team is not None or scope.supervising)
        if types or oversee:
            yield _document_reviews(scope, types, oversee)
        yield _reading_requests(scope, types, oversee)
    if scope.modules.get("training") and (not scope.team or supervisor):
        yield _training(scope, supervisor)
        yield _competency(scope)
        yield _credentials(scope)
        yield _declarations(scope)
    if not scope.team and REVIEW_CAPABILITY in scope.capabilities:
        yield _activity_reviews()
    yield _certificates(scope)


def _document_reviews(scope, types, oversee):
    records = Document.objects.all()
    if scope.team:
        records = records.filter(owner_team=scope.team)
    if not oversee:
        records = records.filter(doc_type__in=types)

    records = documents.with_review(
        documents.with_current(records, scope.today), scope.today
    ).filter(review_code__in=(documents.REVIEW_OVERDUE, documents.REVIEW_DUE))
    if not (scope.team or scope.supervising) and signing_policy.is_independent("document_review"):
        uploaded = Version.objects.filter(created_by=scope.user).values("pk")
        records = records.exclude(Q(created_by=scope.user) | Q(current_id__in=uploaded))
    return Source(
        key="document-review",
        label="Document review",
        rows=records,
        day="next_review",
        reference="number",
        url=lambda obj, target: reverse("documents:detail", args=[target]) + "#review-heading",
    )


def _reading_requests(scope, types, oversee):
    requests = ReadingRequest.objects.filter(person__is_machine=False)
    if not scope.supervising:
        requests = requests.filter(person_id__in=scope.owners)
    if not oversee:
        visible = Q(person=scope.user)
        if scope.team:
            visible |= Q(version__document__doc_type__in=types)
        requests = requests.filter(visible)
    return Source(
        key="document-reading",
        label="Document reading",
        rows=reading.waiting_requests(reading.with_standing(requests), scope.today),
        day="asked_on",
        date_label="Asked on",
        late=Value(False),
        target="version__document_id",
        reference="version__document__number",
        url=lambda obj, target: reverse("documents:detail", args=[target]),
    )


def _personnel_rows(scope, records):
    if scope.team:
        return records.filter(person_id__in=scope.owners)
    if not scope.supervising:
        return records.filter(
            Q(person=scope.user) | Q(person__personnel_file__supervisor=scope.user)
        )
    return records


def _credentials(scope):
    records = scoped_credentials(scope.user).filter(
        valid_until__isnull=False, withdrawn_at__isnull=True
    )
    return Source(
        key="personnel-credential",
        label="Personnel credential",
        rows=_personnel_rows(scope, records),
        day="valid_until",
        date_label="Valid until",
        reference=register_number("CRD-", "pk"),
        target="person_id",
        url=lambda obj, target: reverse("training:personnel:detail", args=[target, obj]),
    )


def _declarations(scope):
    records = declaration_records(scope.user).filter(
        stopped_at__isnull=True, person__in=active_staff()
    )
    return Source(
        key="staff-declaration",
        label="Staff declaration",
        rows=_personnel_rows(scope, records),
        day="next_due_on",
        reference=register_number("DEC-", "pk"),
        url=lambda obj, target: reverse("training:declarations:detail", args=[target]),
        reminder_owner="person_id",
    )


def _competency(scope):
    # Restrict the person before looking up the latest result. A voided latest
    # assessment cancels the date, even if a previous assessment had one.
    people = User.objects.filter(training.ACTIVE) if scope.supervising else scope.owners
    latest = (
        Assessment.objects.filter(record_id=OuterRef("pk"))
        .order_by("-number")
        .annotate(
            due_on=Case(
                When(voided=False, then=documents.PlusMonths("assessed_on", "repeat_months")),
                output_field=DateField(),
            )
        )
        .values("due_on")[:1]
    )
    records = AssessmentRecord.objects.filter(person_id__in=people)
    return Source(
        key="competency",
        label="Competency reassessment",
        rows=records.annotate(renew_on=Subquery(latest)),
        day="renew_on",
        date_label="Next assessment",
        url=lambda obj, target: reverse("training:competence:assessment", args=[target]),
    )


def _training(scope, supervisor):
    attendees = Attendance.objects.filter(revision_id=OuterRef("pk"))
    if scope.supervising:
        attendees = attendees.filter(person__in=User.objects.filter(training.ACTIVE))
    else:
        attendees = attendees.filter(person_id__in=scope.owners)
    # The record keeps its identity when a correction supersedes the roster or the date.
    current = (
        training._latest()
        .filter(Exists(attendees), record_id=OuterRef("pk"))
        .annotate(
            next_day=Coalesce("expires_on", documents.PlusMonths("completed_on", "repeat_months"))
        )
        .values("next_day")[:1]
    )

    def url(obj, target):
        if supervisor:
            return reverse("training:detail", args=[target])
        return reverse("training:person", args=[scope.user.pk], query={"kind": "Training"})

    return Source(
        key="training-renewal",
        label="Training renewal",
        rows=TrainingRecord.objects.annotate(renew_on=Subquery(current)),
        day="renew_on",
        date_label="Expiry or repeat date",
        url=url,
    )


def _activity_reviews():
    # The native activity-review schedule counts from the laboratory day of the last signature.
    latest = Review.objects.order_by("-pk").values("pk")[:1]
    interval = ReviewSchedule.objects.filter(pk=1).values("interval_days")
    rows = Review.objects.filter(pk=Subquery(latest)).annotate(
        next_review=ExpressionWrapper(
            TruncDate("signed_at", tzinfo=timezone.get_default_timezone()) + Subquery(interval),
            output_field=DateField(),
        )
    )
    return Source(
        key="activity-review",
        label="Activity review",
        rows=rows,
        day="next_review",
        reference="number",
        url=lambda obj, target: reverse("audit_review:reviews"),
    )


def _certificates(scope):
    certificates = certificate_list_query(scope.user, scope.today)["queryset"]
    administrator = bool(scope.roles.intersection(PROFILE_ROLES))
    # Administrators already monitor all expiries, including records without an owner.
    # A team view always follows assignments to that team.
    if scope.team or not (administrator or scope.supervising):
        certificates = certificates.filter(owner_id__in=scope.owners)

    def destination(record, laboratory):
        if administrator:
            return reverse("lab-certificate-edit", args=[laboratory, record])
        return reverse("lab-profile", args=[laboratory]) + f"#certificate-{record}"

    return Source(
        key="certificate-end",
        label="Certificate, licence or accreditation",
        rows=certificates.filter(certificate_end_condition(scope.today, "ending")),
        day="valid_until",
        date_label="Valid until",
        reference="number",
        target="laboratory_id",
        url=destination,
    )
