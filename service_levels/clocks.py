"""Keep each request's clock current. Called from `hooks.py` inside the desk services'
transactions, with the request already locked; nothing here changes the request itself.

The rules are in `rules.py`. Due times are worked out at creation and when the category or
priority changes, from the most specific active target at that moment. A clock copies the
target's times, calendar, time zone and pause rules. Later target edits apply to
requests created or recalculated afterwards. The calendar's opening hours and holidays are read
whenever a due time is next worked out (creation, recalculation, resuming after a pause,
reopening or a transfer). A transfer takes the destination calendar for the remaining time.
"""

from datetime import UTC, timedelta

from django.db.models import Q
from django.utils import timezone

from .models import BusinessCalendar, RequestClock, ServiceTarget
from .rules import (
    ANSWERED_AT_INTAKE_CHANNELS,
    REACHED_OUTCOMES,
    TargetValues,
    apply_target,
    entry_meets_first_response,
    meet_first_response,
    select_target,
    sync_status,
    transfer_calendar,
)


def target_candidates(category_id, group_id, priority, *, laboratory_id=None, region_id=None):
    """The active targets that can apply, for ordinary values or correlated query expressions.

    select_target orders these by precedence. The category setup list asks only whether that
    selection would return a target.
    """
    scopes = Q(category__isnull=True) | Q(category_id=category_id) | Q(category_id=group_id)
    return ServiceTarget.objects.filter(
        scopes,
        Q(priority="") | Q(priority=priority),
        Q(laboratory__isnull=True) | Q(laboratory_id=laboratory_id),
        Q(region__isnull=True) | Q(region_id=region_id),
        is_active=True,
    )


def applicable_target(category, priority, *, laboratory_id=None, region_id=None):
    """The ticket's saved laboratory and region decide which local targets can apply."""
    candidates = target_candidates(
        category.pk, category.parent_id, priority, laboratory_id=laboratory_id, region_id=region_id
    ).select_related("calendar")
    return select_target(
        candidates,
        category_id=category.pk,
        group_id=category.parent_id,
        priority=priority,
        laboratory_id=laboratory_id,
        region_id=region_id,
    )


def _target(request):
    return applicable_target(
        request.category,
        request.priority,
        laboratory_id=request.laboratory_id,
        region_id=request.region_id,
    )


def _values(target):
    if target is None:
        return None
    return TargetValues(
        target_id=target.pk,
        first_response_minutes=target.first_response_minutes,
        resolution_minutes=target.resolution_minutes,
        calendar_id=target.calendar_id,
        pause_on_third_party=target.pause_on_third_party,
        pause_on_approval=target.pause_on_approval,
    )


def calendar_value(calendar_id):
    """The pure Calendar for a stored calendar id (None: around the clock)."""
    if calendar_id is None:
        return None
    return BusinessCalendar.objects.get(pk=calendar_id).as_calendar()


def _locked_clock(request):
    return (
        RequestClock.objects.select_for_update(of=("self",))
        .select_related("calendar")
        .filter(request=request)
        .first()
    )


def _apply(clock, request, target, now):
    calendar = target.calendar.as_calendar() if target and target.calendar else None
    apply_target(
        clock,
        _values(target),
        start=clock.calendar_started_at or request.created_at,
        now=now,
        calendar=calendar,
    )
    return calendar


def _calendar(clock):
    if clock.calendar:
        return clock.calendar.as_calendar(timezone=clock.effective_timezone)
    return None


def _sync(clock, request, now, calendar):
    sync_status(
        clock,
        request.status,
        waiting_for_approval=(
            clock.pause_on_approval and request.approval_states.filter(state="waiting").exists()
        ),
        start=clock.calendar_started_at or request.created_at,
        now=now,
        calendar=calendar,
    )


def start(request, now=None):
    """Create the clock of a new request, if a target applies."""
    return _start(request, _target(request), now or timezone.now())


def _start(request, target, now, *, transferred=False, clock=None):
    if target is None:
        return None
    if clock is None:
        clock = RequestClock(request=request)
    if transferred:
        clock.calendar_started_at = now
        clock.elapsed_before_transfer = timedelta()
        clock.paused_seconds = clock.paused_microseconds = 0
    calendar = _apply(clock, request, target, now)
    if request.channel in ANSWERED_AT_INTAKE_CHANNELS:
        meet_first_response(clock, request.created_at)
    elif transferred and clock.first_response_due_at and not clock.first_response_met_at:
        # No clock at intake, but a first answer may already be on the ticket.
        entries = request.entries.exclude(kind="event").order_by("created_at", "pk")
        answered = (
            entries.exclude(pk=entries.values("pk")[:1])
            .filter(
                Q(kind="reply", author_capacity="laboratory")
                | Q(kind="contact", contact_outcome__in=REACHED_OUTCOMES)
            )
            .values_list("created_at", flat=True)
            .first()
        )
        if answered:
            meet_first_response(clock, answered)
    _sync(clock, request, now, calendar)
    clock.save()
    return clock


def recalculate(request, now=None):
    """Category or priority changed: take the target that applies now. Met clocks stay."""
    now = now or timezone.now()
    clock = _locked_clock(request)
    target = _target(request)
    if clock is None:
        # No target applied before: the clock starts now, counted from the request's creation.
        return _start(request, target, now)
    calendar = _apply(clock, request, target, now)
    _sync(clock, request, now, calendar)
    clock.save()
    return clock


def status_changed(request, now=None, *, approval_only=False):
    now = now or timezone.now()
    clock = _locked_clock(request)
    if clock is None or (approval_only and not clock.pause_on_approval):
        return None
    _sync(clock, request, now, _calendar(clock))
    clock.save()
    return clock


def _clock_record(clock):
    """Values as they stood at the move, including the zone and both deadlines."""

    def stamp(value):
        return value.astimezone(UTC).isoformat() if value else None

    return {
        "target_id": clock.target_id,
        "calendar_id": clock.calendar_id,
        "calendar_name": clock.calendar.name if clock.calendar_id else "Around the clock",
        "timezone": clock.effective_timezone,
        "elapsed_seconds": clock.elapsed_before_transfer // timedelta(seconds=1),
        "elapsed_microseconds": clock.elapsed_before_transfer.microseconds,
        "paused_since": stamp(clock.paused_since),
        "paused_seconds": clock.paused_seconds,
        "paused_microseconds": clock.paused_microseconds,
        "first_response_minutes": clock.first_response_minutes,
        "first_response_due_at": stamp(clock.first_response_due_at),
        "first_response_met_at": stamp(clock.first_response_met_at),
        "first_response_missed": clock.first_response_missed,
        "resolution_minutes": clock.resolution_minutes,
        "resolution_due_at": stamp(clock.resolution_due_at),
        "resolution_met_at": stamp(clock.resolution_met_at),
        "resolution_missed": clock.resolution_missed,
    }


def transfer(request, *, before, after):
    """Move the locked ticket's clocks as part of its attributed transfer event."""
    clock = _locked_clock(request)
    target = _target(request)
    now = timezone.now().astimezone(UTC)
    if clock:
        before["clock"] = _clock_record(clock)
    if clock is None or clock.target_id is None:
        clock = _start(request, target, now, transferred=True, clock=clock)
        if clock is None:
            return
    elif target:
        transfer_calendar(
            clock,
            start=clock.calendar_started_at or request.created_at,
            now=now,
            old_calendar=_calendar(clock),
            calendar=target.calendar.as_calendar() if target.calendar else None,
            target=_values(target),
        )
        clock.save()
    after["clock"] = {**_clock_record(clock), "transferred_at": now.isoformat()}


def _is_first_entry(request, entry):
    """The words a request was opened with are not a response to it."""
    first = request.entries.exclude(kind="event").order_by("created_at", "pk").first()
    return first is not None and first.pk == entry.pk


def entry_added(request, entry):
    meets = entry_meets_first_response(
        kind=entry.kind,
        # The capacity recorded on the entry when written (desk.models.AuthorCapacity), never the
        # author's account today.
        author_is_staff=entry.recorded_capacity() == "laboratory",
        contact_outcome=entry.contact_outcome or "",
    )
    if not meets or _is_first_entry(request, entry):
        return None
    clock = _locked_clock(request)
    if clock is not None and meet_first_response(clock, entry.created_at):
        clock.save()
    return clock
