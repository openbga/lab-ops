"""Reads of controlled documents. Every page, list and download of the module starts here: the
module must be on (404 otherwise, so its addresses do not exist while it is off) and the reader a
staff account with a laboratory role (403 otherwise).

Every staff role reads every document and the version in effect on it. The other versions (drafts,
versions in review, approved ones not yet in effect, withdrawn and retired ones) are read by
supervisors, who manage documents, and by the holders of the capability that approves the
document's type: what the laboratory no longer uses stays out of everyone else's way.
"""

from datetime import date, timedelta

from django.db.models import (
    Case,
    CharField,
    DateField,
    Exists,
    F,
    Func,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce, Greatest, TruncDate
from django.utils import timezone

from accounts.roles import ROLES, require_role
from attachments import scanning
from core.modules import require_enabled

from . import services
from .models import Document, Review, ReviewOutcome, Version, VersionState

MODULE = services.MODULE


def staff_documents(user):
    require_role(user, *ROLES)
    require_enabled(MODULE)
    return Document.objects.all()


def in_effect(today):
    """Versions in effect on `today`: approved, effective from `today` or earlier, and not
    retired by then."""
    return Version.objects.filter(
        Q(retired_on__isnull=True) | Q(retired_on__gt=today),
        state=VersionState.APPROVED,
        effective_from__lte=today,
    )


def with_current(documents, today):
    """Annotate each document with its version in effect on `today` (current_id, current_label,
    current_from; None when there is none) and whether a version is in review
    (has_review)."""
    current = in_effect(today).filter(document=OuterRef("pk")).order_by("-effective_from", "-pk")
    return documents.annotate(
        current_id=Subquery(current.values("pk")[:1]),
        current_label=Subquery(current.values("label")[:1]),
        current_from=Subquery(current.values("effective_from")[:1]),
        has_review=Exists(
            Version.objects.filter(document=OuterRef("pk"), state=VersionState.IN_REVIEW)
        ),
    )


class PlusMonths(Func):
    """A date plus a whole number of months, as a date: the same day of the month, or the last
    day of a shorter month (PostgreSQL's date + interval; services.add_months in Python)."""

    output_field = DateField()

    def as_sql(self, compiler, connection, **extra_context):
        day, months = self.get_source_expressions()
        day_sql, day_params = compiler.compile(day)
        months_sql, months_params = compiler.compile(months)
        return (
            f"CAST(({day_sql}) + make_interval(months => ({months_sql})::integer) AS date)",
            (*day_params, *months_params),
        )


# Review states of a document's version in effect (with_review, review_state).
REVIEW_OVERDUE = "overdue"
REVIEW_DUE = "due"
REVIEW_NOT_DUE = "not_due"
REVIEW_REVISION = "revision_needed"
REVIEW_LABELS = {
    REVIEW_OVERDUE: "Overdue",
    REVIEW_DUE: "Due",
    REVIEW_NOT_DUE: "Not yet due",
    REVIEW_REVISION: "Revision needed",
}
REVIEW_TONES = {
    REVIEW_OVERDUE: "danger",
    REVIEW_DUE: "warning",
    REVIEW_NOT_DUE: "neutral",
    REVIEW_REVISION: "warning",
}


def with_review(documents, today):
    """Annotate documents already annotated by with_current(documents, today) with the periodic
    review of their version in effect: the latest review of that version, the one signed last
    (last_review_on, last_review_outcome); next_review, the day the next review falls due: the
    review period after the later of the day the version took effect and the day of its latest
    review that found no change needed (None without a review period, without a version in
    effect, and once the document is retired or being retired); review_rank, which sorts by it
    with undated documents last; and review_code, where the review stands on `today`: a REVIEW_*
    code, or "" for none."""
    # The latest review is the one signed last: reviews of a document are written one at a time
    # under its lock (services.review_version), so their ids follow the order they were signed,
    # whatever day each server process's clock gave them.
    latest = Review.objects.filter(version=OuterRef("current_id")).order_by("-pk")
    clear = latest.filter(outcome=ReviewOutcome.NO_CHANGE)
    annotated = documents.annotate(
        last_review_on=Subquery(latest.values("reviewed_on")[:1]),
        last_review_outcome=Subquery(latest.values("outcome")[:1]),
        last_clear_on=Subquery(clear.values("reviewed_on")[:1]),
    ).annotate(
        next_review=Case(
            When(
                Q(review_months__isnull=True)
                | Q(current_id__isnull=True)
                | Q(retired_on__isnull=False),
                then=Value(None, output_field=DateField()),
            ),
            default=PlusMonths(
                Greatest(F("current_from"), Coalesce(F("last_clear_on"), F("current_from"))),
                F("review_months"),
            ),
            output_field=DateField(),
        ),
    )
    return annotated.annotate(
        review_rank=Coalesce(F("next_review"), Value(date.max)),
        review_code=Case(
            When(Q(retired_on__isnull=False) | Q(current_id__isnull=True), then=Value("")),
            When(last_review_outcome=ReviewOutcome.REVISION_NEEDED, then=Value(REVIEW_REVISION)),
            When(next_review__isnull=True, then=Value("")),
            When(next_review__lt=today, then=Value(REVIEW_OVERDUE)),
            When(
                next_review__lte=today + timedelta(days=services.REVIEW_DUE_DAYS),
                then=Value(REVIEW_DUE),
            ),
            default=Value(REVIEW_NOT_DUE),
            output_field=CharField(),
        ),
    )


def with_approval(documents, today):
    """Annotate documents with the approval of their version in effect on `today` (the version
    with_current names), as signed: the signer's name as it stood when they signed
    (current_approver) and the laboratory's day they signed on, whatever zone a caller has
    activated (current_approved_on); None without a version in effect."""
    current = in_effect(today).filter(document=OuterRef("pk")).order_by("-effective_from", "-pk")
    latest = Review.objects.filter(version=OuterRef("current_id")).order_by("-pk")
    return documents.annotate(
        current_approver=Subquery(current.values("approval__signer_name")[:1]),
        current_signed_at=Subquery(current.values("approval__signed_at")[:1]),
        last_review_name=Subquery(latest.values("sign_off__signer_name")[:1]),
        last_review_signed_at=Subquery(latest.values("sign_off__signed_at")[:1]),
        current_approved_on=TruncDate(
            Subquery(current.values("approval__signed_at")[:1]),
            tzinfo=timezone.get_default_timezone(),
        ),
    )


def review_due(documents):
    """Of documents annotated by with_review, those whose review needs attention: the latest
    review of the version in effect found a revision needed, or the next review falls due within
    services.REVIEW_DUE_DAYS days or has passed."""
    return documents.filter(review_code__in=(REVIEW_REVISION, REVIEW_OVERDUE, REVIEW_DUE))


def not_retired(documents, today):
    return documents.filter(Q(retired_on__isnull=True) | Q(retired_on__gt=today))


def reads_every_version(user, document, types=None):
    """Whether `user` reads every version of `document`, not only the one in effect: a manager,
    or an approver of its type (`types`, services.approvable_types, when the caller has read
    them)."""
    if services.may_manage(user):
        return True
    types = services.approvable_types(user) if types is None else types
    return document.doc_type in types


def readable_version(user, version_id, today=None):
    """The version `user` may download, with its document, or Version.DoesNotExist (the view's
    404): the version in effect for every staff role, any version for those who read every
    version of its document."""
    today = today or services.laboratory_today()
    documents = staff_documents(user)
    version = (
        Version.objects.select_related("document")
        .filter(pk=version_id, document__in=documents)
        .first()
    )
    if version is None:
        raise Version.DoesNotExist
    if version.status(today) == "effective" or reads_every_version(user, version.document):
        return version
    raise Version.DoesNotExist


def file_bytes(version):
    """The bytes of one version the caller has already authorized."""
    from .models import VersionFile

    data = VersionFile.objects.filter(version=version).values_list("data", flat=True).first()
    if data is None:
        raise Version.DoesNotExist
    scanning.require_available(version, data)
    return data
