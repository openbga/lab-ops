"""SQL expressions for ticket days, independent of the time zone used to display times.

A ticket keeps its own laboratory even when a team moves. Use that laboratory's current
zone, falling back to the organization. One-laboratory installations keep their original
calendar dates and elapsed 24-hour periods, even when the first laboratory has a zone set.
"""

from datetime import timedelta

from django.conf import settings
from django.db.models import Case, DateField, DateTimeField, Exists, Func, Value, When
from django.db.models.functions import Cast, Coalesce, ExtractDay, NullIf

from locations.timezones import additional_laboratories


def _zone(prefix=""):
    return Coalesce(NullIf(f"{prefix}laboratory__timezone", Value("")), Value(settings.TIME_ZONE))


def _in_zone(zone, moment):
    # PostgreSQL timezone() converts an instant to a local timestamp and vice versa.
    return Func(zone, moment, function="timezone", output_field=DateTimeField())


def local_day(moment, *, prefix=""):
    """The date at the ticket's performing laboratory, for a field or timestamp expression."""
    zone = Case(
        When(Exists(additional_laboratories()), then=_zone(prefix)),
        default=Value(settings.TIME_ZONE),
    )
    return Cast(_in_zone(zone, moment), DateField())


def age_days(moment, now):
    """Calendar dates crossed since the event. The event's own day is day zero."""
    return ExtractDay(local_day(Value(now)) - local_day(moment))


def after_days(moment, days):
    """An instant the given number of days later at the same local clock time.

    Convert back *after* adding the days to the local timestamp. PostgreSQL uses the
    later occurrence of a repeated time and moves a missing time forward by the gap.
    In a single laboratory, doing the arithmetic in UTC preserves the elapsed period.
    """
    zone = Case(When(Exists(additional_laboratories()), then=_zone()), default=Value("UTC"))
    return _in_zone(zone, _in_zone(zone, moment) + timedelta(days=days))
