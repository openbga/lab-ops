"""A decision's own clock starts when the step is asked, even on a paused ticket."""

from datetime import timedelta

from django.core.exceptions import ValidationError

from service_levels.business_time import add_business_duration


def due_at(asked_at, hours, calendar):
    if hours is None:
        return None
    schedule = calendar.as_calendar() if calendar else None
    deadline = add_business_duration(asked_at, timedelta(hours=hours), schedule)
    if deadline is None:
        raise ValidationError(
            "The approval calendar has too few opening hours in the next three years. "
            "Review the target and the calendar."
        )
    return deadline
