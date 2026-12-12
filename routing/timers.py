"""Scheduled ticket rules. One pass per live state entry or running target, per ticket.

The timeline supplies the identity of an entry independently of edits to the ticket, its
clocks or the rules. A target starts over on reopening, never just because a rule changed
priority and the clock was recalculated.
"""

from collections import Counter, defaultdict
from datetime import UTC, timedelta

from django.db import OperationalError, transaction
from django.db.models import CharField, Count, Exists, OuterRef, Q, Subquery, Value
from django.db.models.functions import Cast, Coalesce, Concat
from django.utils import timezone

from desk.models import EntryKind, RequestEntry, ServiceRequest, Status
from desk.notifications import breach_still_running
from jobs.locks import is_lock_unavailable, share_lock
from service_levels.business_time import business_seconds_between
from service_levels.clocks import calendar_value
from service_levels.models import BusinessCalendar, RequestClock
from service_levels.rules import STOPPED_STATUSES

from . import actions, engine
from .models import Event, Outcome, Rule, RuleRun

EVENTS = (Event.TARGET, Event.ELAPSED)
CLOCKS = {"response": "first_response", "resolution": "resolution"}
BATCH = 500


def _entries(ticket_id, key):
    entries = RequestEntry.objects.filter(request_id=ticket_id, kind=EntryKind.EVENT)
    if key in CLOCKS:
        entries = entries.filter(event_action="status_changed", event_data__old=Status.RESOLVED)
    elif key == "unassigned":
        # Moving between teams with nobody assigned does not start another wait.
        entries = entries.filter(event_action="assigned", event_data__assignee_id=None).exclude(
            event_data__old_assignee_id=None
        )
    else:
        entries = entries.filter(event_action="status_changed", event_data__new=key)
    return entries.order_by("-pk")


def _finished(key, rule_ids):
    """Avoid locking every long-running ticket again every few minutes. A pass is finished
    if it stopped, or if every current rule for this entry has already been considered."""
    entry_id = Subquery(_entries(OuterRef("request_id"), key).values("pk")[:1])
    occurrence = Concat(Value(f"{key}:"), Coalesce(Cast(entry_id, CharField()), Value("opened")))
    runs = RuleRun.objects.filter(request_id=OuterRef("pk"), occurrence=occurrence)
    return Exists(
        runs.values("request_id")
        .annotate(
            seen=Count("pk", filter=Q(rule_id__in=rule_ids)),
            stopped=Count(
                "pk", filter=Q(matched=True, outcome=Outcome.APPLIED, revision__stop=True)
            ),
        )
        .filter(Q(stopped__gt=0) | Q(seen=len(rule_ids)))
    )


def _possible(key, timers, now):
    if key == "response":
        return ~Q(status__in=STOPPED_STATUSES) & Q(
            clock__first_response_due_at__lt=now, clock__first_response_met_at=None
        )
    if key == "resolution":
        return ~Q(status__in=STOPPED_STATUSES) & Q(
            clock__resolution_due_at__lt=now,
            clock__resolution_met_at=None,
            clock__paused_since=None,
        )
    state = Q(assignee_id=None) if key == "unassigned" else Q(status=key)
    if all(t["business"] for t in timers):
        state &= Q(clock__target_id__isnull=False)
    minutes = min(t["minutes"] for t in timers)
    return state & Q(created_at__lte=now - timedelta(minutes=minutes))


def _candidates(now):
    """Only a shortlist. Decide from the current rules and the locked ticket below."""
    groups = defaultdict(dict)
    rules = Rule.objects.filter(retired=False, current__event__in=EVENTS)
    for rule_id, timer in rules.values_list("pk", "current__timer"):
        groups[timer.get("target") or timer["state"]][rule_id] = timer
    possible = Q(pk__in=[])
    for key, group in groups.items():
        possible |= _possible(key, group.values(), now) & ~_finished(key, list(group))
    return ServiceRequest.objects.filter(possible).exclude(status=Status.CLOSED).order_by("pk")


def _due(ticket, key, revisions, clock, now):
    """Map each due rule to its occurrence. Only an applied stop ends this occurrence,
    and stays in effect even after the rule that stopped it is retired or edited."""
    if key in CLOCKS:
        if ticket.status in STOPPED_STATUSES or not breach_still_running(clock, CLOCKS[key], now):
            return {}
    elif key != ticket.status and not (key == "unassigned" and ticket.assignee_id is None):
        return {}
    entry = _entries(ticket.pk, key).values_list("pk", "created_at").first()
    entry_id, since = entry or ("opened", ticket.created_at)
    occurrence = f"{key}:{entry_id}"
    runs = ticket.rule_runs.filter(occurrence=occurrence)
    seen = set()
    for rule_id, matched, outcome, stop in runs.values_list(
        "rule_id", "matched", "outcome", "revision__stop"
    ):
        if matched and outcome == Outcome.APPLIED and stop:
            return {}
        seen.add(rule_id)
    pending = [r for r in revisions if r.rule_id not in seen]
    if key not in CLOCKS and pending:
        elapsed = business_seconds_between(since, now, None)
        business = 0
        if clock and clock.target_id is not None and any(r.timer["business"] for r in pending):
            share_lock(BusinessCalendar, [clock.calendar_id], nowait=True)
            business = business_seconds_between(since, now, calendar_value(clock.calendar_id))
        pending = [
            r
            for r in pending
            if (business if r.timer["business"] else elapsed) >= 60 * r.timer["minutes"]
        ]
    return {r.rule_id: occurrence for r in pending}


@transaction.atomic
def _run_ticket(pk, now):
    ticket = ServiceRequest.objects.select_for_update(nowait=True).filter(pk=pk).first()
    if ticket is None or ticket.status == Status.CLOSED:
        return 0
    # Lock in the same order as the desk. A priority action can recalculate this clock.
    clock = RequestClock.objects.select_for_update(nowait=True).filter(request=ticket).first()
    revisions = engine.published(EVENTS)
    groups = defaultdict(list)
    for revision in revisions:
        groups[revision.timer.get("target") or revision.timer["state"]].append(revision)
    occurrences = {}
    for key, group in groups.items():
        occurrences.update(_due(ticket, key, group, clock, now))
    if not occurrences:
        return 0
    # Simultaneous timers read the same facts and stay in published order, even
    # when their thresholds, states and clocks differ.
    return actions.fire_timed(
        request=ticket,
        revisions=[r for r in revisions if r.rule_id in occurrences],
        occurrence=occurrences,
        now=now,
    )


def ticket_rule_timers(now=None):
    """A busy ticket is left for the next run, without holding up later pages."""
    now = (now or timezone.now()).astimezone(UTC)
    counts = Counter(ticket_rules=0)
    candidates = _candidates(now).values_list("pk", flat=True)
    after = None
    while True:
        page = candidates if after is None else candidates.filter(pk__gt=after)
        ids = list(page[:BATCH])
        if not ids:
            return dict(counts)
        for pk in ids:
            try:
                counts["ticket_rules"] += _run_ticket(pk, now)
            except (OperationalError, engine.Busy) as exc:
                if not isinstance(exc, engine.Busy) and not is_lock_unavailable(exc):
                    raise
                counts["busy"] += 1
        after = ids[-1]
