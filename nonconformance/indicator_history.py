"""Record history for indicator definitions, manual values and review decisions."""

from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.formats import date_format

from core import history
from core.models import AuditEvent
from desk.report_forms import month_key

from . import indicators
from .indicator_models import IndicatorReview, IndicatorValue
from .indicator_periods import period_for


def _indicator_subject(actor, pk):
    indicator = get_object_or_404(history.locked(indicators.visible_indicators(actor)), pk=pk)
    return history.Subject(
        indicator, indicator.number, reverse("nonconformance:indicator-detail", args=(pk,))
    )


def _child(actor, model, pk):
    records = model.objects.filter(indicator__in=indicators.visible_indicators(actor))
    return get_object_or_404(history.locked(records.select_related("indicator")), pk=pk)


def _child_subject(record, label, period_start):
    indicator = record.indicator
    url = reverse(
        "nonconformance:indicator-detail",
        args=(indicator.pk,),
        query={"period": month_key(period_start)},
    )
    return history.Subject(record, f"{indicator.number} · {label}", url)


def _value_subject(actor, pk):
    record = _child(actor, IndicatorValue, pk)
    period = period_for(record.indicator, record.month)
    return _child_subject(
        record, f"Manual value for {date_format(record.month, 'F Y')}", period.start
    )


def _review_subject(actor, pk):
    record = _child(actor, IndicatorReview, pk)
    month = date_format(record.period_start, "F Y")
    return _child_subject(record, f"Review for period starting {month}", record.period_start)


def _indicator_fields(indicator):
    return {
        "Name": indicator.name,
        "Definition": indicator.definition,
        "Owner ID": indicator.owner_id,
        "First month": indicator.starts_on,
        "Review interval (months)": indicator.review_months,
        "Measure": indicator.get_measure_display(),
        "Problem reason ID": indicator.problem_reason_id,
        "Direction": indicator.get_direction_display(),
        "Target": indicator.target,
        "Unit": indicator.unit,
        "Created by ID": indicator.created_by_id,
        "Created at": indicator.created_at,
        "Retired at": indicator.retired_at,
    }


def _value_fields(record):
    return {
        "Indicator ID": record.indicator_id,
        "Month": record.month,
        "Value": record.value,
        "Note": record.note,
        "Recorded by ID": record.recorded_by_id,
        "Recorded at": record.recorded_at,
    }


def _review_fields(record):
    return {
        "Indicator ID": record.indicator_id,
        "First month": record.period_start,
        "Last month": record.period_end,
        "Action decided": record.action,
        "Recorded by ID": record.recorded_by_id,
        "Recorded at": record.recorded_at,
    }


def _events(record, *actions):
    return AuditEvent.objects.filter(
        object_type=record._meta.label_lower, object_id=str(record.pk), action__in=actions
    )


ADAPTERS = {
    "indicator": history.Adapter(
        "Quality indicator",
        _indicator_subject,
        _indicator_fields,
        lambda record: _events(
            record, "indicator.created", "indicator.changed", "indicator.retired"
        ),
    ),
    "indicator_value": history.Adapter(
        "Manual indicator value",
        _value_subject,
        _value_fields,
        lambda record: _events(record, "indicator_value.recorded", "indicator_value.corrected"),
    ),
    "indicator_review": history.Adapter(
        "Indicator review",
        _review_subject,
        _review_fields,
        lambda record: _events(record, "indicator_review.recorded", "indicator_review.corrected"),
    ),
}
