"""Service dates and local clock readings for a standing pickup."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo


def next_date(schedule, after=None):
    """First scheduled day in the inclusive range, strictly later than any previous ticket."""
    last = schedule.last_on or date.max
    if not schedule.weekdays or (after is not None and after >= last):
        return None
    day = schedule.first_on
    if after is not None and after >= day:
        day = after + timedelta(days=1)
    offset = min((weekday - day.weekday()) % 7 for weekday in schedule.weekdays)
    if offset <= (last - day).days:
        return day + timedelta(days=offset)
    return None


def window(schedule, day):
    """Use the first reading of a repeated time and move missing readings forward by the gap."""
    zone = ZoneInfo(schedule.time_zone)
    start = datetime.combine(day, schedule.starts_at)
    end = datetime.combine(day, schedule.ends_at)
    opens = start.replace(tzinfo=zone, fold=0).astimezone(UTC)
    closes = end.replace(tzinfo=zone, fold=0).astimezone(UTC)
    if closes <= opens:
        # A missing start may have moved up to or beyond a real end.
        closes = opens + (end - start)
    return opens, closes
