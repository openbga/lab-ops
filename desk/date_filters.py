"""Laboratory day boundaries shared by ticket list filters and dashboard counts."""

from datetime import date, datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone


def laboratory_day_start(day):
    """The first instant of `day` in the laboratory's zone, whatever zone is active."""
    return timezone.make_aware(datetime.combine(day, time.min), timezone.get_default_timezone())


def between_dates(field, start=None, end=None):
    """Inclusive laboratory dates as a half-open interval on the stored timestamp."""
    period = Q()
    if start:
        period &= Q(**{f"{field}__gte": laboratory_day_start(start)})
    if end and end < date.max:
        period &= Q(**{f"{field}__lt": laboratory_day_start(end + timedelta(days=1))})
    return period
