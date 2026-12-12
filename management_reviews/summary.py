"""Live counts from the review's saved date range, read under current access and switches."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date

from django.db.models import Count, Exists, OuterRef, Q
from django.shortcuts import get_object_or_404

from core.concurrency import one_reading
from core.models import SignOff
from core.modules import is_enabled
from desk.date_filters import between_dates
from desk.reporting import complaint_counts, target_counts
from desk.selectors import staff_requests
from documents.models import Review as DocumentReview
from documents.selectors import staff_documents
from internal_audits import assessment_selectors
from internal_audits import selectors as audit_selectors
from nonconformance.capa_selectors import staff_capas
from nonconformance.indicator_models import IndicatorReview
from nonconformance.indicators import visible_indicators
from nonconformance.models import CapaClosing, CapaStatus
from nonconformance.proficiency import staff_events
from nonconformance.selectors import staff_nonconformances
from training.selectors import records as training_records

from . import selectors


@dataclass(frozen=True)
class Row:
    label: str
    value: int


@dataclass(frozen=True)
class Section:
    title: str
    rows: tuple[Row, ...]
    note: str = ""


@dataclass(frozen=True)
class _DateRange:
    start: date
    end: date

    def dates(self, field):
        """The same deployment-calendar filter the desk's monthly aggregates consume."""
        return between_dates(field, self.start, self.end)


def _desk(actor, period, now):
    tickets = staff_requests(actor).filter(category__is_restricted=False)
    opened = period.dates("created_at")
    targets = target_counts(period, now)
    complaints = complaint_counts(period)
    activity = (
        opened
        | targets["response_due"].filter
        | period.dates("resolved_at")
        | complaints["complaints_closed"].filter
    )
    totals = tickets.filter(activity).aggregate(
        opened=Count("pk", filter=opened), **targets, **complaints
    )
    pending = totals["response_due"] - totals["response_met"] - totals["response_missed"]
    return Section(
        "Tickets and service targets",
        (
            Row("Tickets opened", totals["opened"]),
            Row("Complaints opened", totals["complaints_opened"]),
            Row("Complaints closed", totals["complaints_closed"]),
            Row("First response targets met", totals["response_met"]),
            Row("First response targets missed", totals["response_missed"]),
            Row("First response targets pending", pending),
            Row("Resolution targets met", totals["resolution_met"]),
            Row("Resolution targets missed", totals["resolution_missed"]),
        ),
        "First responses count by deadline and resolutions by latest resolution date. "
        "Complaint counts use the current complaint flag and the opening or closing date. "
        "Ticket counts exclude restricted categories.",
    )


def _corrective_action(actor, period):
    nonconformances = staff_nonconformances(actor)
    capas = staff_capas(actor)
    sign_offs = SignOff.objects.filter(period.dates("signed_at"))
    signed = CapaClosing.objects.filter(capa__in=capas, sign_off_id__in=sign_offs.values("pk"))
    legacy = capas.filter(
        period.dates("closed_at"),
        ~Exists(CapaClosing.objects.filter(capa=OuterRef("pk"))),
        status=CapaStatus.CLOSED,
    )
    return Section(
        "Nonconformance and corrective action",
        (
            Row(
                "Nonconformances raised", nonconformances.filter(period.dates("raised_at")).count()
            ),
            Row("CAPAs opened", capas.filter(period.dates("raised_at")).count()),
            Row("CAPA closings", signed.count() + legacy.count()),
        ),
        "Each signed closing counts. A CAPA closed before signatures were required counts "
        "while it remains closed.",
    )


def _proficiency(actor, period):
    totals = (
        staff_events(actor)
        .filter(period.dates("evaluated_at"))
        .aggregate(
            acceptable_count=Count("pk", filter=Q(acceptable=True)),
            unacceptable_count=Count("pk", filter=Q(acceptable=False)),
        )
    )
    return Section(
        "Proficiency testing",
        (
            Row("Acceptable evaluations", totals["acceptable_count"]),
            Row("Unacceptable evaluations", totals["unacceptable_count"]),
        ),
        "Counts use the date of each event’s latest evaluation.",
    )


def _indicators(actor, period):
    reviews = IndicatorReview.objects.filter(
        indicator__in=visible_indicators(actor), period_end__gte=period.start.replace(day=1)
    )
    final_month = period.end.replace(day=1)
    # period_end stores the start of the final month. The period ends on that month's last day.
    if period.end.day == monthrange(period.end.year, period.end.month)[1]:
        reviews = reviews.filter(period_end__lte=final_month)
    else:
        reviews = reviews.filter(period_end__lt=final_month)
    return Section(
        "Quality indicators",
        (Row("Indicator reviews", reviews.count()),),
        "Reviews count when the last day of the period they cover falls within these dates.",
    )


def _audits(actor, period):
    reported = audit_selectors.staff_audits(actor).filter(period.dates("reported_at"))
    findings = audit_selectors.staff_findings(actor).filter(
        audit__in=reported, withdrawn_at__isnull=True
    )
    visits = assessment_selectors.staff_assessments(actor).filter(
        visited_on__range=(period.start, period.end)
    )
    return Section(
        "Internal audits and external assessments",
        (
            Row("Internal audit reports signed", reported.count()),
            Row("Findings in those reports", findings.count()),
            Row("External assessment visits", visits.count()),
        ),
        "Findings count while they remain on the signed reports. Visits count by visit date.",
    )


def _training(actor, period):
    completed = training_records(actor).filter(completed_on__range=(period.start, period.end))
    return Section(
        "Training",
        (Row("Training records completed", completed.count()),),
        "Each record counts once by the completion date on its latest revision.",
    )


def _documents(actor, period):
    reviews = DocumentReview.objects.filter(
        document__in=staff_documents(actor), reviewed_on__range=(period.start, period.end)
    )
    return Section(
        "Controlled documents", (Row("Periodic document reviews signed", reviews.count()),)
    )


def counts(actor, review, *, now) -> tuple[Section, ...]:
    """Reauthorize the saved review and aggregate the enabled modules in one reading."""
    with one_reading():
        actor = selectors.require_manager(actor)
        visible = selectors.visible_reviews(actor).only("starts_on", "ends_on")
        current = get_object_or_404(visible, pk=review.pk)
        period = _DateRange(current.starts_on, current.ends_on)
        sections = [_desk(actor, period, now)]
        if is_enabled("nonconformance"):
            sections.extend(
                (
                    _corrective_action(actor, period),
                    _proficiency(actor, period),
                    _indicators(actor, period),
                )
            )
        if is_enabled("internal_audits"):
            sections.append(_audits(actor, period))
        if is_enabled("training"):
            sections.append(_training(actor, period))
        if is_enabled("documents"):
            sections.append(_documents(actor, period))
        return tuple(sections)
