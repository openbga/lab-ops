"""Trend rules and the trends they reach (docs/product.md "Trends"): reads, changes, the count the
scheduled job makes, and its email notice.

Ticket and complaint rules count unrestricted tickets in chosen categories, by category or client.
The ticket ids and group at the count are permanent. Every read checks both the original and
current categories. A reader sees a trend only while enough unrestricted tickets remain in
their scope. Only the organization-wide count can withdraw a pending trend below threshold, freeing
the group without rewriting the records it counted.

A supervisor writes a nonconformance rule: which records it counts (those of the sources it names,
or every source), counted together or by area, source or both, over the last `period_days`
laboratory days (today included), and the threshold. The scheduled job `count_trends` counts each
rule that is not retired, and a rule is counted too when it is written or changed. A group whose
count reaches the threshold becomes a trend reached (`TRD-000123`): it keeps the rule as it stood,
the group, the first day counted and the nonconformances counted, and waits for a supervisor's CAPA
decision. Each nonconformance is counted by each rule at most once (TrendCount), so the next trend
of the same rule needs records not counted before, and while a trend of a rule and group waits for
its decision that group reaches no other. A record with no area is not counted by a rule that
counts by area. Every status counts: a closed record still happened.

What a rule counts (its sources and grouping) is fixed when it is written; its name, period and
threshold change with a reason, and it is retired with a reason, never deleted. A trend already
reached keeps what it counted. The decision is recorded once: a CAPA opened for the trend (origin
Trend), an open CAPA linked, or no CAPA with the reason.

Every change runs in one transaction that holds the acting account (accounts.acting), then the
module's switch (core.modules.lock_enabled), then locks the record it changes: the rule; for a
decision linking a CAPA, the CAPA and then the trend, as every change touching a CAPA and another
record does; otherwise the trend. It compares the revision the page showed, decides who may make
the change from the accounts as they stand under those locks (a supervisor writes rules and records
decisions; every staff role reads both), writes the change with its audit event (values before and
after) and advances the revision. Linking a CAPA advances the CAPA's revision and records it in its
history.

The outbox tells each active supervisor with access and email notices enabled, except whoever
saved the rule. A notice names the trend and links to its page. Sending checks the recipient's
current role and scope again, as well as the module switch and any decision already recorded.
"""

from collections import Counter
from datetime import datetime, time, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, connection, transaction
from django.db.models import Case, Count, F, IntegerField, OuterRef, Q, When
from django.db.models.functions import Coalesce
from django.http import Http404
from django.utils import timezone
from django.utils.crypto import salted_hmac

from accounts.acting import acting_change
from accounts.roles import require_staff
from core import history
from core.audit import record_event, snapshot
from core.modules import ModuleOff, is_enabled, lock_enabled, require_enabled
from desk.models import ServiceRequest
from desk.permissions import is_supervisor
from desk.selectors import staff_requests
from jobs.locks import is_lock_unavailable, share_lock
from taxonomy.models import RequestCategory
from taxonomy.services import offered_categories

from . import capa_services
from . import services as nc_services
from .models import (
    AREA_GROUPINGS,
    NC_GROUPINGS,
    PERIOD_LIMITS,
    SOURCE_GROUPINGS,
    THRESHOLD_LIMITS,
    TICKET_GROUPINGS,
    TREND_PREFIX,
    Capa,
    CapaOrigin,
    CapaStatus,
    Nonconformance,
    Source,
    TicketKind,
    Trend,
    TrendCount,
    TrendDecision,
    TrendGrouping,
    TrendRule,
    compared,
)

MODULE = "nonconformance"
TOPIC = "nonconformance.trend"  # jobs.registry.NOTICE_TOPICS
EVENT = "trend_reached"
PHRASE = (
    "A trend rule was reached. The trend waits for a supervisor's decision on whether a CAPA is "
    "needed."
)
SUBJECT_TEMPLATE = "nonconformance/email/trend_subject.txt"
BODY_TEMPLATE = "nonconformance/email/trend_body.txt"
SUPERVISOR_GROUPS = ("supervisor", "admin")  # admin includes the supervisor role

KEEPER = "A supervisor writes, changes and retires trend rules."
DECIDER = "A supervisor records a trend's CAPA decision."
RULE_STALE = "This trend rule changed after you opened it. Reload it and review the latest details."
TREND_STALE = "This trend changed after you opened it. Reload it and review the latest details."
RETIRED = "This trend rule is retired."
DECIDED = "The CAPA decision on this trend is already recorded."
UNCHANGED = "Change at least one detail before saving."
NAME_LIMIT = 120
NOTE_LIMIT = 2000


# ------------------------------------------------------------------------------ reads


def staff_rules(user):
    """Every trend rule, for a staff account while the module is on (404 otherwise)."""
    require_staff(user)
    require_enabled(MODULE)
    return TrendRule.objects.all()


def _unrestricted_counts(tickets=None):
    # A move between categories must never revive a ticket whose original group
    # is restricted, even though the new category is visible to everyone.
    counts = TrendCount.objects.filter(
        ticket__category__is_restricted=False,
        counted_category__is_restricted=False,
    )
    return counts if tickets is None else counts.filter(ticket_id__in=tickets.values("pk"))


def _visible_ticket_count(tickets=None):
    # Only the organization-wide recount can withdraw a trend. A reader losing access
    # to one of its tickets must not withdraw it for other readers.
    totals = (
        _unrestricted_counts(tickets)
        .filter(trend_id=OuterRef("pk"))
        .order_by()
        .values("trend_id")
        .annotate(total=Count("pk"))
        .values("total")
    )
    return Coalesce(totals, 0)


def staff_trends(user):
    """Trends that still have enough unrestricted records to reach their threshold."""
    tickets = staff_requests(user)
    require_enabled(MODULE)
    return visible_trends(tickets)


def visible_trends(tickets):
    """The trends supported by an authorized ticket queryset. The audit workspace and job
    history read their own records even when the quality module has since been disabled."""
    # Keep the original count for history only. Filtering and sorting, including the
    # dashboard's waiting row and CAPA links, use exactly what the reader can see now.
    return (
        Trend.objects.exclude(decision=TrendDecision.WITHDRAWN)
        .annotate(
            visible_count=Case(
                When(grouping__in=TICKET_GROUPINGS, then=_visible_ticket_count(tickets)),
                default=F("count"),
                output_field=IntegerField(),
            )
        )
        .filter(~Q(grouping__in=TICKET_GROUPINGS) | Q(visible_count__gte=F("threshold")))
    )


def waiting(trends):
    """Trends waiting for their CAPA decision."""
    return trends.filter(decision="")


def counted_records(trend):
    """The nonconformances `trend` counted, oldest first."""
    return Nonconformance.objects.filter(trend_counts__trend=trend).order_by("raised_at", "pk")


def counted_tickets(user, trend):
    """An old trend reference must not disclose even a partial group below threshold."""
    tickets = staff_requests(user)
    require_enabled(MODULE)
    visible = visible_trends(tickets).filter(pk=trend.pk)
    members = _unrestricted_counts().filter(trend__in=visible)
    return (
        tickets.filter(pk__in=members.values("ticket_id"))
        .select_related("category", "client")
        .order_by("created_at", "pk")
    )


def ticket_categories():
    """Offered to supervisors when writing a rule."""
    return offered_categories().filter(is_restricted=False)


def category_label(category):
    return f"{category.parent.name} / {category.name}" if category.parent_id else category.name


def describe_rule(rule):
    if rule.ticket_kind:
        return (
            rule.get_ticket_kind_display() + " in " + ", ".join(c["label"] for c in rule.categories)
        )
    return describe_sources(rule.sources)


def describe_sources(sources):
    """What a rule counts, as people read it."""
    labels = dict(Source.choices)
    if not sources:
        return "Every nonconformance"
    return "Nonconformances from: " + ", ".join(labels.get(value, value) for value in sources)


# ------------------------------------------------------------------------------ counting


def period_start(today, days):
    """The first laboratory day of a period of `days` days that ends with `today`."""
    return today - timedelta(days=days - 1)


def area_key(area):
    """An area as the count compares it (compared)."""
    return compared(area)


def laboratory_zone():
    """The laboratory's time zone (settings.TIME_ZONE), whatever zone a caller has activated:
    its days are the ones a period counts."""
    return timezone.get_default_timezone()


def _group(grouping, source, area):
    """(key, source, area as written) of a record's group under `grouping`; None when the record
    has no area and the grouping counts by area."""
    parts, group_source, group_area = [], "", ""
    if grouping in AREA_GROUPINGS:
        key = area_key(area)
        if not key:
            return None
        parts.append(f"area:{key}")
        group_area = area.strip()  # as written on the oldest record counted
    if grouping in SOURCE_GROUPINGS:
        parts.append(f"source:{source}")
        group_source = source
    return "|".join(parts), group_source, group_area


def _groups(rule, first, now):
    """Map each group key to its source, label and members oldest first, excluding records
    already counted by this rule. Members are nonconformance ids or (ticket, category) id pairs."""
    since = timezone.make_aware(datetime.combine(first, time.min), laboratory_zone())
    if rule.ticket_kind:
        return _ticket_groups(rule, since, now)
    records = Nonconformance.objects.filter(raised_at__gte=since, raised_at__lte=now)
    if rule.sources:
        records = records.filter(source__in=rule.sources)
    records = records.exclude(
        pk__in=TrendCount.objects.filter(rule=rule).values("nonconformance_id")
    )
    groups = {}
    for pk, source, area in records.order_by("raised_at", "pk").values_list("pk", "source", "area"):
        found = _group(rule.grouping, source, area)
        if found is None:
            continue
        key, group_source, group_area = found
        groups.setdefault(key, (group_source, group_area, []))[2].append(pk)
    return groups


def _ticket_groups(rule, since, now):
    """Count tickets by stable ids, not names. Recheck under shared locks, ticket before
    category as in desk.services.update_properties. Never wait on a busy desk row in a count."""
    rows = ServiceRequest.objects.filter(
        created_at__gte=since,
        created_at__lte=now,
        category__is_restricted=False,
        category_id__in=[entry["id"] for entry in rule.categories],
    ).exclude(pk__in=TrendCount.objects.filter(rule=rule).values("ticket_id"))
    if rule.ticket_kind == TicketKind.COMPLAINT:
        rows = rows.filter(is_complaint=True)
    if rule.grouping == TrendGrouping.CLIENT:
        rows = rows.filter(client_id__isnull=False)
    ids = share_lock(ServiceRequest, rows.values_list("pk", flat=True), nowait=True)
    share_lock(RequestCategory, [entry["id"] for entry in rule.categories], nowait=True)
    groups = {}
    for ticket in (
        rows.filter(pk__in=ids)
        .select_related("category__parent", "client")
        .only("category__name", "category__parent__name", "client__name", "client__account_number")
        .order_by("created_at", "pk")
    ):
        if rule.grouping == TrendGrouping.CLIENT:
            key, label = f"client:{ticket.client_id}", ticket.client.name
            if ticket.client.account_number:
                label += f" ({ticket.client.account_number})"
        else:
            key, label = f"category:{ticket.category_id}", category_label(ticket.category)
        groups.setdefault(key, ("", label, []))[2].append((ticket.pk, ticket.category_id))
    return groups


def _locked_tickets(trend, *, tickets=None, nowait=False):
    """Hold membership and restrictions until a decision, withdrawal or notice commits."""
    pairs = list(trend.counted.values_list("ticket_id", "counted_category_id"))
    ids = share_lock(ServiceRequest, (pk for pk, _ in pairs), nowait=nowait)
    current = ServiceRequest.objects.filter(pk__in=ids).values_list("category_id", flat=True)
    original = {category for _, category in pairs}
    share_lock(RequestCategory, original.union(current), nowait=nowait)
    return list(
        _unrestricted_counts(tickets).filter(trend=trend).values_list("ticket_id", flat=True)
    )


def ticket_reading(ids):
    """A form's membership check, without copying ticket numbers or ids into the form."""
    return salted_hmac("trend.tickets", ",".join(map(str, sorted(ids)))).hexdigest()


@history.change(automatic_reason="Too few unrestricted tickets remain.")
def _withdraw_ineligible(rule, now, actor):
    # Never invalidate a later run's trend, or a decision made while the job waited.
    # Most runs find none. Only re-lock members of candidates below the threshold.
    pending = (
        Trend.objects.filter(rule=rule, decision="", reached_at__lte=now)
        .alias(total=_visible_ticket_count())
        .filter(total__lt=F("threshold"))
    )
    for trend in pending.select_for_update(nowait=True).order_by("pk"):
        if len(_locked_tickets(trend, nowait=True)) < trend.threshold:
            _decide(
                actor,
                trend,
                TrendDecision.WITHDRAWN,
                note="Too few unrestricted tickets remain.",
                decided_at=now,
            )


@history.change
def count_rule(rule, *, now, actor):
    """Count `rule` (locked by the caller, in the transaction that holds the module's switch) at
    `now`, and record each trend it reaches, with its records, audit event and notices. Returns
    the trends reached."""
    first = period_start(timezone.localdate(now, laboratory_zone()), rule.period_days)
    if rule.ticket_kind:
        _withdraw_ineligible(rule, now, actor)
    # The groups with a trend waiting at `now`: still waiting, or decided after `now` (a decision
    # recorded after a scheduled run read its clock), so the next trend of a group is counted, and
    # dated, after the decision on the one before it.
    waiting_keys = set(
        Trend.objects.filter(rule=rule)
        .filter(Q(decision="") | Q(decided_at__gt=now))
        .values_list("group_key", flat=True)
    )
    reached = []
    groups = _groups(rule, first, now)
    for key, (group_source, label, ids) in sorted(groups.items()):
        if len(ids) < rule.threshold or key in waiting_keys:
            continue
        trend = Trend.objects.create(
            rule=rule,
            rule_revision=rule.revision,
            rule_name=rule.name,
            sources=list(rule.sources),
            grouping=rule.grouping,
            period_days=rule.period_days,
            threshold=rule.threshold,
            group_key=key,
            group_source=group_source,
            group_area="" if rule.ticket_kind else label,
            ticket_group=label if rule.ticket_kind else "",
            counted_from=first,
            reached_at=now,
            count=len(ids),
            raised_by=actor,
        )
        history.track("trend", trend, created=True)
        trend.number = f"{TREND_PREFIX}{trend.pk:06d}"
        trend.save(update_fields=["number"])
        if rule.ticket_kind:
            members = [
                TrendCount(trend=trend, rule=rule, ticket_id=pk, counted_category_id=category)
                for pk, category in ids
            ]
            # Audit review must not retain ticket ids or totals after a restriction.
            details = {"ticket_kind": rule.ticket_kind}
        else:
            members = [TrendCount(trend=trend, rule=rule, nonconformance_id=pk) for pk in ids]
            details = {"count": trend.count, "nonconformance_ids": ids}
        TrendCount.objects.bulk_create(members)
        record_event(
            actor=actor,
            action="trend.reached",
            obj=trend,
            after={
                "number": trend.number,
                "rule_id": rule.pk,
                "grouping": trend.grouping,
                "group_source": group_source,
                "period_days": trend.period_days,
                "threshold": trend.threshold,
                "counted_from": first.isoformat(),
                **details,
            },
        )
        _record_notices(trend, actor)
        reached.append(trend)
    return reached


def count_trends(now=None):
    """The scheduled job (jobs.registry): count every rule that is not retired, each in its own
    transaction with the module's switch held and the rule locked, as it stood at `now` (the run's
    clock). A rule someone is changing at that moment, or one the services wrote or changed after
    `now` (counted by its own save), is left for the next run, and one retired meanwhile is not
    counted; with the module off the job does nothing."""
    from jobs.actor import system_account

    now = now or timezone.now()
    counts = Counter({"rules": 0, "trends": 0, "busy": 0})
    if not is_enabled(MODULE):
        return dict(counts)
    rule_ids = list(
        TrendRule.objects.filter(retired_at__isnull=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    actor = None
    for index, rule_id in enumerate(rule_ids):
        actor = actor or system_account(nowait=True)
        if actor is None:
            # Created on first use under the job settings' lock, which someone saving them
            # holds: every rule waits for the next run.
            counts["busy"] += len(rule_ids) - index
            break
        try:
            with transaction.atomic():
                lock_enabled(MODULE)
                rule = (
                    TrendRule.objects.select_for_update(nowait=True)
                    .filter(pk=rule_id, retired_at__isnull=True)
                    .first()
                )
                if rule is None:  # retired since the list was read
                    continue
                if rule.changed_at is not None and rule.changed_at > now:
                    # Written or changed after this run read its clock, and counted then: the
                    # run would count it as it stood before the change. The next run counts it.
                    counts["busy"] += 1
                    continue
                reached = count_rule(rule, now=now, actor=actor)
        except ModuleOff:
            break
        except OperationalError as exc:
            if not is_lock_unavailable(exc):
                raise
            counts["busy"] += 1
            continue
        counts["rules"] += 1
        counts["trends"] += len(reached)
    return dict(counts)


# ------------------------------------------------------------------------------ rules


def _name(value):
    name = " ".join((value or "").split())
    if not name:
        raise ValidationError({"name": "Give the rule a name."})
    if len(name) > NAME_LIMIT:
        raise ValidationError({"name": f"Keep the name to {NAME_LIMIT} characters."})
    return name


def _whole(value, field, limits, message):
    if type(value) is not int or not limits[0] <= value <= limits[1]:
        raise ValidationError({field: message})
    return value


def _period(value):
    low, high = PERIOD_LIMITS
    return _whole(value, "period_days", PERIOD_LIMITS, f"Enter a period of {low} to {high} days.")


def _threshold(value):
    low, high = THRESHOLD_LIMITS
    return _whole(value, "threshold", THRESHOLD_LIMITS, f"Enter a threshold of {low} to {high}.")


def _sources(values):
    chosen = set(values or ())
    unknown = chosen - set(Source.values)
    if unknown:
        raise ValidationError({"sources": "Choose sources from the list."})
    return [value for value in Source.values if value in chosen]  # in the list's order


def _categories(ticket_kind, values):
    if not ticket_kind and not values:
        return []
    if ticket_kind not in TicketKind.values:
        raise ValidationError({"ticket_kind": "Choose tickets or complaints."})
    ids = set(values or ())
    if not ids or any(type(pk) is not int or not 0 < pk < 2**63 for pk in ids):
        raise ValidationError({"categories": "Choose at least one unrestricted category."})
    share_lock(RequestCategory, ids)
    parents = RequestCategory.objects.filter(pk__in=ids).values_list("parent_id", flat=True)
    share_lock(RequestCategory, parents)
    categories = list(ticket_categories().filter(pk__in=ids))
    if len(categories) != len(ids):
        raise ValidationError(
            {"categories": "Choose active, unrestricted categories from the list."}
        )
    return [{"id": c.pk, "label": category_label(c)} for c in categories]


def _save_count(rule, now, actor):
    try:
        reached = count_rule(rule, now=now, actor=actor)
        if rule.ticket_kind and reached:
            # A rule save counts for the organization. Its confirmation and redirect
            # describe only the new trends the writer may actually open.
            return list(staff_trends(actor).filter(pk__in=[t.pk for t in reached]).order_by("pk"))
        return reached
    except OperationalError as exc:
        if not is_lock_unavailable(exc):
            raise
        raise ValidationError("Someone is changing a ticket or trend. Try saving again.") from exc


def _grouping(value, ticket_kind):
    if value not in (TICKET_GROUPINGS if ticket_kind else NC_GROUPINGS):
        raise ValidationError({"grouping": "Choose how the records are counted."})
    return value


NAME_IN_USE = "Another rule in use has this name. Choose another name."


# pg_advisory_xact_lock key the services hold while they compare and write a rule's name, so two
# saves at the same moment take turns: "LabOpTrn" in ASCII.
NAMES_LOCK = 0x4C61624F7054726E


def _name_free(name, rule=None):
    """Refuse `name` when another rule in use has it, compared as `compared` does (letter case,
    spaces and compatibility forms ignored), read under the names' lock held until the change
    commits."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [NAMES_LOCK])
    others = TrendRule.objects.filter(retired_at__isnull=True)
    if rule is not None:
        others = others.exclude(pk=rule.pk)
    key = compared(name)
    if any(compared(other) == key for other in others.values_list("name", flat=True)):
        raise ValidationError({"name": NAME_IN_USE})
    return name


def _keeper(actor):
    """The acting account as it stands now, refused unless it is a supervisor."""
    actor = nc_services._current_actor(actor)
    if not is_supervisor(actor):
        raise PermissionDenied(KEEPER)
    return actor


def _rule_values(rule):
    return {"name": rule.name, "period_days": rule.period_days, "threshold": rule.threshold}


@acting_change
@history.change
def create_rule(
    *, actor, name, grouping, period_days, threshold, sources=(), ticket_kind="", categories=()
):
    """Write a trend rule (a supervisor) and count it at once. Returns (rule, trends reached)."""
    require_staff(actor)
    lock_enabled(MODULE)
    actor = _keeper(actor)
    if ticket_kind and sources:
        raise ValidationError("Ticket rules cannot count nonconformance sources.")
    rule = TrendRule.objects.create(
        name=_name_free(_name(name)),  # waits for the names' lock first
        sources=_sources(sources),
        grouping=_grouping(grouping, ticket_kind),
        categories=_categories(ticket_kind, categories),
        ticket_kind=ticket_kind,
        period_days=_period(period_days),
        threshold=_threshold(threshold),
        created_by=actor,
    )
    # Counted at the moment it was written, read after every lock it waited for, so its first
    # trend is never dated before the rule existed (its period, as any count's, may include the
    # days before).
    now = rule.created_at
    rule.changed_at = now
    history.track("trend-rule", rule, created=True)
    rule.save(update_fields=["changed_at"])
    record_event(actor=actor, action="trend_rule.created", obj=rule, after=snapshot(rule))
    return rule, _save_count(rule, now, actor)


def _lock_rule(actor, rule, expected_revision):
    require_staff(actor)
    lock_enabled(MODULE)
    locked = TrendRule.objects.select_for_update().filter(pk=getattr(rule, "pk", rule)).first()
    if locked is None:
        raise Http404("No such trend rule.")
    actor = _keeper(actor)
    if expected_revision is None or locked.revision != expected_revision:
        raise ValidationError(RULE_STALE)
    if locked.is_retired:
        raise ValidationError(RETIRED)
    history.track("trend-rule", locked)
    return locked, actor


@acting_change
@history.change(propagate_reason=True)
def change_rule(*, actor, rule, expected_revision, name, period_days, threshold, reason):
    """Change a rule's name, period or threshold, with a reason (a supervisor), and count it at
    once. What it counts stays as written. Trends it reached keep the rule as it stood then.
    Returns (rule, trends reached)."""
    rule, actor = _lock_rule(actor, rule, expected_revision)
    values = {
        "name": _name_free(_name(name), rule),
        "period_days": _period(period_days),
        "threshold": _threshold(threshold),
    }
    reason = nc_services._text(reason, "reason", "A reason", NOTE_LIMIT)
    before = _rule_values(rule)
    if values == before:
        raise ValidationError(UNCHANGED)
    for field, value in values.items():
        setattr(rule, field, value)
    now = timezone.now()
    rule.changed_at = now
    rule.revision += 1
    rule.save()
    record_event(
        actor=actor,
        action="trend_rule.changed",
        obj=rule,
        before=before,
        after=_rule_values(rule),
        reason=reason,
    )
    return rule, _save_count(rule, now, actor)


@acting_change
@history.change(propagate_reason=True)
def retire_rule(*, actor, rule, expected_revision, reason):
    """Retire a rule, with a reason (a supervisor): it counts no more. Its trends stay, and one
    waiting for its decision still waits."""
    rule, actor = _lock_rule(actor, rule, expected_revision)
    reason = nc_services._text(reason, "reason", "A reason", NOTE_LIMIT)
    now = timezone.now()
    rule.retired_by, rule.retired_at, rule.retire_reason = actor, now, reason
    rule.changed_at = now
    rule.revision += 1
    rule.save()
    record_event(
        actor=actor,
        action="trend_rule.retired",
        obj=rule,
        before={"retired": False},
        after={"retired": True},
        reason=reason,
    )
    return rule


# ------------------------------------------------------------------------------ the decision


def _lock_trend(actor, trend, expected_revision, reading):
    locked = Trend.objects.select_for_update().filter(pk=getattr(trend, "pk", trend)).first()
    if locked is None:
        raise Http404("No such trend.")
    if locked.counts_tickets:
        ids = _locked_tickets(locked, tickets=staff_requests(actor))
        if len(ids) < locked.threshold or locked.decision == TrendDecision.WITHDRAWN:
            raise Http404("No such trend.")
        if reading != ticket_reading(ids):
            raise ValidationError(TREND_STALE)
    if not locked.is_waiting:
        raise ValidationError(DECIDED)
    if expected_revision is None or locked.revision != expected_revision:
        raise ValidationError(TREND_STALE)
    return locked


def _decider(actor):
    actor = nc_services._current_actor(actor)
    if not is_supervisor(actor):
        raise PermissionDenied(DECIDER)
    return actor


def _decide(actor, trend, decision, capa=None, note="", *, decided_at=None, reason=""):
    history.track("trend", trend)
    before = {"decision": ""}
    trend.decision, trend.capa, trend.decision_note = decision, capa, note
    # A recount can withdraw a trend and reach its successor at the same count clock.
    trend.decided_by, trend.decided_at = actor, decided_at or timezone.now()
    trend.revision += 1
    trend.save()
    after = {"decision": decision}
    if capa is not None:
        after |= {"capa_id": capa.pk, "capa_number": capa.number}
    action = "trend.withdrawn" if decision == TrendDecision.WITHDRAWN else "trend.decided"
    record_event(
        actor=actor, action=action, obj=trend, before=before, after=after, reason=reason or note
    )


def _capa_event(actor, capa, trend, reason):
    record_event(
        actor=actor,
        action="capa.trend_linked",
        reason=reason,
        obj=capa,
        after={"trend_id": trend.pk, "trend_number": trend.number},
    )


@acting_change
@history.change
def open_capa(
    *,
    actor,
    trend,
    expected_revision,
    title,
    problem,
    owner=None,
    reading=None,
    reason="",
    laboratory=None,
):
    """Open a CAPA for a trend waiting for its decision (a supervisor), its origin Trend; the
    trend records it. Returns the CAPA."""
    require_staff(actor)
    lock_enabled(MODULE)
    trend = _lock_trend(actor, trend, expected_revision, reading)
    actor = _decider(actor)
    details = capa_services._details(title, problem, CapaOrigin.TREND)
    if owner is not None:
        owner, actor = capa_services._owner(actor, owner)
        actor = _decider(actor)
    capa = capa_services._create(actor, owner=owner, laboratory=laboratory, **details)
    _decide(actor, trend, TrendDecision.CAPA_OPENED, capa=capa, reason=reason)
    _capa_event(actor, capa, trend, reason)
    return capa


@acting_change
@history.change(propagate_reason=True)
def link_capa(*, actor, trend, expected_revision, capa, reading=None, reason=""):
    """Link a trend waiting for its decision to a CAPA that is not closed (a supervisor). The
    CAPA is locked first, as every change touching a CAPA and another record does, and advances
    its revision."""
    require_staff(actor)
    lock_enabled(MODULE)
    capa = Capa.objects.select_for_update().filter(pk=getattr(capa, "pk", capa)).first()
    trend = _lock_trend(actor, trend, expected_revision, reading)
    actor = _decider(actor)
    if capa is None:
        raise ValidationError({"number": "No CAPA with that number."})
    if capa.status == CapaStatus.CLOSED:
        raise ValidationError({"number": f"{capa.number} is closed: a supervisor can reopen it."})
    history.track("capa", capa)
    _decide(actor, trend, TrendDecision.CAPA_LINKED, capa=capa)
    _capa_event(actor, capa, trend, reason)
    capa_services._save(capa)
    return capa


@acting_change
@history.change(reason_field="note", propagate_reason=True)
def record_no_capa(*, actor, trend, expected_revision, note, reading=None):
    """Record that a trend waiting for its decision needs no CAPA, with the reason (a
    supervisor)."""
    require_staff(actor)
    lock_enabled(MODULE)
    trend = _lock_trend(actor, trend, expected_revision, reading)
    actor = _decider(actor)
    note = nc_services._text(note, "note", "The reason no CAPA is needed", NOTE_LIMIT)
    _decide(actor, trend, TrendDecision.NO_CAPA, note=note)
    return trend


# ------------------------------------------------------------------------------ the notice


def supervisors_to_tell(exclude=()):
    """Active staff supervisors with an email address who have not turned their notices off,
    except the accounts in `exclude` and automated accounts."""
    from accounts.models import User
    from desk.notifications import notices_enabled
    from jobs.actor import system_account_ids

    excluded = {pk for pk in (*exclude, *system_account_ids()) if pk is not None}
    people = (
        User.objects.filter(
            notices_enabled(),
            is_active=True,
            client_id__isnull=True,
            groups__name__in=SUPERVISOR_GROUPS,
        )
        .exclude(email="")
        .exclude(pk__in=excluded)
        .distinct()
        .order_by("pk")
    )
    return list(people)


def _can_receive(person, trend):
    if not trend.counts_tickets:
        return True
    try:
        return staff_trends(person).filter(pk=trend.pk).exists()
    except PermissionDenied:  # the recipient lost their role during the count
        return False


def _record_notices(trend, actor):
    from jobs import outbox

    notices = [
        outbox.record(
            recipient=person,
            topic=TOPIC,
            object_id=trend.pk,
            reference=trend.number,
            events=[EVENT],
        )
        for person in supervisors_to_tell(exclude=(actor.pk,))
        if _can_receive(person, trend)
    ]
    outbox.send_after_commit([notice.pk for notice in notices])


def prepare_trend_notice(notice):
    """At each sending attempt (jobs.outbox): None when the notice no longer applies (the module
    is off, the trend is gone or decided, or the recipient is no longer an active staff
    supervisor with an address who wants notices); otherwise the notice, naming the trend's
    number only, with a link to its page. The module's switch, the trend, the recipient's account
    and roles are held until the notice is sent; one someone is changing leaves it for a later
    attempt."""
    from django.template.loader import render_to_string
    from django.urls import reverse

    from accounts.models import User
    from accounts.roles import held_roles
    from desk import notifications
    from desk.permissions import SUPERVISOR_ROLES
    from jobs.actor import is_system_account
    from jobs.outbox import Prepared

    try:
        lock_enabled(MODULE)
    except ModuleOff:
        return None
    if not share_lock(Trend, [notice.object_id]):
        return None
    trend = Trend.objects.filter(pk=notice.object_id).first()
    if trend is None or not trend.is_waiting:
        return None
    if trend.counts_tickets:
        notifications.hold_staff_recipient(notice.recipient_id)
    share_lock(User, [notice.recipient_id], nowait=True)
    person = (
        User.objects.filter(pk=notice.recipient_id, is_active=True, client_id__isnull=True)
        .exclude(email="")
        .first()
    )
    if person is None or is_system_account(person):
        return None
    roles = held_roles(person, nowait=True, mode="key share")
    if not roles.intersection(SUPERVISOR_ROLES) or not notifications.wants_notices(person):
        return None
    if trend.counts_tickets:
        tickets = staff_requests(person, roles=roles)
        if len(_locked_tickets(trend, tickets=tickets, nowait=True)) < trend.threshold:
            return None
    path = reverse("nonconformance:trend-detail", args=[trend.pk])
    context = {
        "number": trend.number,
        "event_phrase": PHRASE,
        "lab_name": notifications.lab_name(),
        "sign_in_url": notifications.sign_in_url(path),
    }
    subject = " ".join(render_to_string(SUBJECT_TEMPLATE, context).split())
    body = render_to_string(BODY_TEMPLATE, context)
    return Prepared(to=person.email, subject=subject, body=body, event=EVENT)
