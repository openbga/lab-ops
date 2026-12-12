"""Review periods use whole deployment-calendar months, anchored to the first month."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime

from django.utils import timezone


def this_month(now=None) -> date:
    day = timezone.localdate(now, timezone.get_default_timezone())
    return day.replace(day=1)


def _index(month: date) -> int:
    if not isinstance(month, date) or isinstance(month, datetime) or month.day != 1:
        raise ValueError("Choose the first day of a calendar month.")
    return month.year * 12 + month.month - 1


def shift(month: date, offset: int) -> date:
    year, index = divmod(_index(month) + offset, 12)
    return date(year, index + 1, 1)


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    due_on: date
    previous_start: date | None
    next_start: date | None

    def months(self) -> tuple[date, ...]:
        return tuple(shift(self.start, n) for n in range(_index(self.end) - _index(self.start) + 1))

    def complete(self, current: date) -> bool:
        return self.end < current


def period_for(indicator, month: date) -> Period:
    """Retirement closes the final period at the end of the retirement month."""
    first, last = indicator.starts_on, indicator.ends_on
    elapsed = _index(month) - _index(first)
    if elapsed < 0 or (last is not None and month > last):
        raise ValueError("This month falls outside the indicator's schedule.")
    length = indicator.review_months
    start = shift(month, -(elapsed % length))
    end = shift(start, length - 1)
    if last is not None:
        end = min(end, last)
    following = shift(end, 1)
    return Period(
        start=start,
        end=end,
        due_on=following.replace(day=monthrange(following.year, following.month)[1]),
        previous_start=shift(start, -length) if start > first else None,
        next_start=following if end != last else None,
    )
