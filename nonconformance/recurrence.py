"""Recurrence after a CAPA closes (docs/product.md "Recurrence watch"): the watch a closing starts,
the nonconformances it marks as possible recurrences, the decision on each, and its email notice.

The laboratory sets how many days a closed CAPA is watched (CapaSettings.recurrence_watch_days,
kept by supervisors; empty: no watch). Closing a CAPA signs the watch it starts with the closing:
the period and the (area, source) pairs of the nonconformances linked to it that have an area
(models.compared: letter case, spaces and compatibility forms ignored). The watch begins at the
closing's moment and lasts to the end of the laboratory day `period` days after the closing's day;
reopening the CAPA ends it. A nonconformance raised while a watch is in force, with an area and
source it watches for, is marked as a possible recurrence of that CAPA (PossibleRecurrence) when it
is raised, or when a correction of its area or source makes it match a watch that was in force when
it was raised. A record linked to the CAPA itself is not marked, nor one a watch marked before. The
CAPA's owner or a supervisor records once whether it is a recurrence, with a note.

Closing and reopening a CAPA, changing its owner and saving the period hold the watches' lock
(WATCH_LOCK) exclusively, and raising or correcting a nonconformance holds it shared, right after
the module's switch and before any record or person they lock (services._hold_watches). So a
record raised while a closing signs is raised either before the watch begins (and is not marked)
or after it is committed (and is marked), a record raised while a reopening ends a watch is marked
only when it was raised before the end, and the owner a mark's notice goes to is the CAPA's owner
until the mark commits. Whether a watch was in force when a record was raised compares moments
only (RecurrenceWatch.ends_at), so it no longer changes.

Marking writes the mark and an audit event on both records (ids and numbers only) without changing
either record's revision: no form of theirs depends on it. The decision locks the CAPA, then the
mark, compares the mark's revision the page showed, decides who may record it from the CAPA and
the account as they stand under those locks, and records an event on both records with the note as
its reason.

When a record is marked, the CAPA's owner is told through the outbox (jobs.outbox), unless the
owner raised or corrected it: the notice names the two numbers and links to the CAPA's page,
nothing else. At sending it no longer applies once the decision is recorded, the module is off, or
the recipient is no longer the CAPA's owner and an active staff account.
"""

from datetime import UTC, datetime, time, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, connection, transaction
from django.db.models import Q
from django.http import Http404
from django.utils import timezone

from accounts.acting import acting_change
from accounts.roles import require_staff
from core import history
from core.audit import record_event
from core.modules import ModuleOff, lock_enabled, require_enabled
from desk.permissions import is_supervisor
from jobs.locks import is_lock_unavailable

from .models import (
    WATCH_LIMITS,
    Capa,
    CapaLink,
    CapaSettings,
    Nonconformance,
    PossibleRecurrence,
    RecurrenceDecision,
    RecurrenceWatch,
    compared,
)

MODULE = "nonconformance"
TOPIC = "nonconformance.recurrence"  # jobs.registry.NOTICE_TOPICS
EVENT = "possible_recurrence"
PHRASE = (
    "A new nonconformance may be a recurrence of the problem a closed CAPA answered. The CAPA's "
    "owner or a supervisor records whether it is one."
)
SUBJECT_TEMPLATE = "nonconformance/email/recurrence_subject.txt"
BODY_TEMPLATE = "nonconformance/email/recurrence_body.txt"

DECIDER = "The CAPA's owner or a supervisor records whether this is a recurrence."
STALE = (
    "This possible recurrence changed after you opened it. Reload it and review the latest details."
)
DECIDED = "Whether this is a recurrence is already recorded."
NOTE_LIMIT = 2000

# pg_advisory_xact_lock key of the watches: "LabOpRec" in ASCII. Held exclusively by a CAPA's
# closing and reopening and by a save of the period, shared by raising a nonconformance.
WATCH_LOCK = 0x4C61624F70526563


def hold_watches(*, exclusive):
    """Hold the watches' lock until the transaction ends (module docstring)."""
    function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {function}(%s)", [WATCH_LOCK])


def start_of_day(day, zone):
    """The first moment of the laboratory day `day` in `zone`, in UTC: its midnight, the first one
    where midnight happens twice, or, where the clock skipped midnight, the moment the day began."""
    naive = datetime.combine(day, time.min)
    first, second = (naive.replace(tzinfo=zone, fold=fold).astimezone(UTC) for fold in (0, 1))
    low, high = min(first, second), max(first, second)
    if low.astimezone(zone).date() >= day:
        return low
    # Midnight was skipped: the day began at the jump, between the two readings of midnight.
    while high - low > timedelta(microseconds=1):
        middle = low + (high - low) / 2
        if middle.astimezone(zone).date() >= day:
            high = middle
        else:
            low = middle
    return high


def laboratory_zone():
    """The laboratory's time zone (settings.TIME_ZONE), whatever zone a caller has activated: its
    days are the ones a watch lasts."""
    return timezone.get_default_timezone()


# ------------------------------------------------------------------------------ reads


def staff_marks(user):
    """Every possible recurrence, for a staff account while the module is on (404 otherwise)."""
    require_staff(user)
    require_enabled(MODULE)
    return PossibleRecurrence.objects.all()


def waiting(marks):
    """Possible recurrences waiting for their decision."""
    return marks.filter(decision="")


def watch_days():
    """The laboratory's watch period in days as it stands (0: no watch)."""
    days = CapaSettings.objects.filter(pk=1).values_list("recurrence_watch_days", flat=True).first()
    return days or 0


def watch_pairs(capa):
    """The (area, source) pairs a closing of `capa` now would watch for: those of the
    nonconformances linked to it now that have an area, the earliest link first, each pair once
    (areas compared as models.compared does, the first spelling kept). [{"area", "key",
    "source"}]."""
    pairs, seen = [], set()
    links = (
        CapaLink.objects.filter(capa=capa, removed_at__isnull=True)
        .order_by("added_at", "pk")
        .values_list("nonconformance__area", "nonconformance__source")
    )
    for area, source in links:
        key = compared(area)
        if not key or (key, source) in seen:
            continue
        seen.add((key, source))
        pairs.append({"area": area.strip(), "key": key, "source": source})
    return pairs


def watch_facts(capa):
    """What a closing of `capa` now signs of the watch it starts (capa_services.closing_facts):
    the period (0: none set). The pairs it watches for are those of the linked nonconformances the
    closing signs, each with its area and source (watch_pairs reads the same records)."""
    return {"days": watch_days()}


def signed_pairs(facts):
    """The (area, source label) pairs a signed CAPA closing's watch watches for, from its linked
    nonconformances as signed: those with an area, each pair once (watch_pairs' rule)."""
    pairs, seen = [], set()
    for item in facts.get("nonconformances", []):
        key = compared(item.get("area", ""))
        if not key or (key, item.get("source")) in seen:
            continue
        seen.add((key, item.get("source")))
        pairs.append({"area": item["area"].strip(), "source": item.get("source", "")})
    return pairs


def watches_of(capa):
    """The watches `capa`'s closings started, newest first."""
    return RecurrenceWatch.objects.filter(capa=capa).order_by("-started_at", "-pk")


def marks_of_capa(capa):
    """The possible recurrences of `capa`'s watches, oldest first, with their records."""
    return (
        PossibleRecurrence.objects.filter(watch__capa=capa)
        .select_related("nonconformance", "decided_by", "marked_by", "watch")
        .order_by("marked_at", "pk")
    )


def marks_of_nc(nc):
    """The possible recurrences marked on `nc`, oldest first, with their CAPAs."""
    return (
        PossibleRecurrence.objects.filter(nonconformance=nc)
        .select_related("watch__capa", "decided_by", "marked_by")
        .order_by("marked_at", "pk")
    )


def in_force(watch, at):
    """Whether `watch` was in force at `at`: moments only (its start, the start of the day after
    its last day, its early end), never a date read in today's time zone."""
    return watch.started_at <= at < watch.ends_at and (
        watch.ended_at is None or at < watch.ended_at
    )


def _covering(at):
    """The watches in force at `at` (in_force)."""
    return RecurrenceWatch.objects.filter(started_at__lte=at, ends_at__gt=at).filter(
        Q(ended_at__isnull=True) | Q(ended_at__gt=at)
    )


def can_decide(user, capa):
    """The CAPA's owner or a supervisor records whether a mark of its watch is a recurrence."""
    return bool(capa.owner_id and user.pk == capa.owner_id) or is_supervisor(user)


# ------------------------------------------------------------------------------ the watch


def start_watch(*, capa, closing, started_at, actor):
    """The watch the closing `closing` of `capa` starts at `started_at` (its signing): called by
    capa_services.close, under the watches' lock and with the CAPA and its linked records locked,
    so the period and pairs are those the closing signed. None when the laboratory has set no
    period or no linked record has an area."""
    days, pairs = watch_days(), watch_pairs(capa)
    if not days or not pairs:
        return None
    zone = laboratory_zone()
    last = timezone.localdate(started_at, zone) + timedelta(days=days)
    # The moment the last day ends, fixed now in the laboratory's zone; the last day is read back
    # from it, so a date the zone's calendar skips is never named as the last day.
    # In UTC before any arithmetic (an aware time in the laboratory's zone subtracts on its wall
    # clock, which a skipped date or a fold would mislead), at the day's real first moment.
    ends_at = start_of_day(last + timedelta(days=1), zone)
    watch = RecurrenceWatch.objects.create(
        capa=capa,
        closing=closing,
        period_days=days,
        started_at=started_at,
        ends_on=timezone.localdate(ends_at - timedelta(microseconds=1), zone),
        ends_at=ends_at,
        zone=str(zone),
        pairs=pairs,
    )
    record_event(
        actor=actor,
        action="capa.recurrence_watch_started",
        obj=capa,
        after={
            "watch_id": watch.pk,
            "closing": closing.number,
            "period_days": days,
            "ends_on": watch.ends_on.isoformat(),
            "pairs": [{"area": pair["area"], "source": pair["source"]} for pair in pairs],
        },
    )
    return watch


def end_watch(*, capa, actor, at):
    """End `capa`'s watch still in force at `at` (capa_services.reopen, under the watches' lock
    and the CAPA's, before the CAPA leaves Closed: the database ends a watch itself, naming nobody,
    when a CAPA leaves Closed with its watch still running, migration 0010). Returns the watch
    ended, or None."""
    watch = (
        RecurrenceWatch.objects.select_for_update()
        .filter(capa=capa, ended_at__isnull=True)
        .order_by("-started_at", "-pk")
        .first()
    )
    if watch is None or not in_force(watch, at):
        return None
    watch.ended_at, watch.ended_by = at, actor
    watch.save(update_fields=["ended_at", "ended_by"])
    record_event(
        actor=actor,
        action="capa.recurrence_watch_ended",
        obj=capa,
        before={"watch_id": watch.pk, "ends_on": watch.ends_on.isoformat()},
        after={"watch_id": watch.pk, "ended_at": at.isoformat()},
    )
    return watch


# ------------------------------------------------------------------------------ marking


@history.change(
    automatic_reason="The area and source match a recurrence watch.", propagate_reason=True
)
def mark(nc, actor):
    """Mark `nc` (just raised, or locked by a correction of its area or source) as a possible
    recurrence of each CAPA whose watch was in force when it was raised and watches for its area
    and source, except a CAPA it is linked to now and a watch that marked it before. Records the
    events and the notices. Returns the marks."""
    key = compared(nc.area)
    if not key:
        return []
    linked = set(
        CapaLink.objects.filter(nonconformance=nc, removed_at__isnull=True).values_list(
            "capa_id", flat=True
        )
    )
    watches = (
        _covering(nc.raised_at)
        .filter(pairs__contains=[{"key": key, "source": nc.source}])
        .exclude(marks__nonconformance=nc)
        .exclude(capa_id__in=linked)
        .select_related("capa")
        .order_by("started_at", "pk")
    )
    marks = []
    ids = {watch.capa_id for watch in watches}
    if not ids:
        return []
    # A correction already holds its NC. Do not wait in reverse order for a CAPA
    # whose owner may be changing a link to this same NC.
    try:
        with transaction.atomic():
            capas = {
                row.pk: row
                for row in Capa.objects.select_for_update(nowait=True)
                .filter(pk__in=ids)
                .order_by("pk")
            }
    except OperationalError as error:
        if not is_lock_unavailable(error):
            raise
        raise ValidationError("A watched CAPA is changing. Try saving again.") from error
    for watch in watches:
        capa = capas[watch.capa_id]
        history.track("capa", capa)
        row = PossibleRecurrence.objects.create(
            watch=watch,
            nonconformance=nc,
            area=nc.area,
            source=nc.source,
            marked_at=timezone.now(),
            marked_by=actor,
        )
        payload = {
            "possible_recurrence_id": row.pk,
            "watch_id": watch.pk,
            "capa_id": capa.pk,
            "capa_number": capa.number,
            "nonconformance_id": nc.pk,
            "nonconformance_number": nc.number,
        }
        record_event(
            actor=actor, action="nonconformance.possible_recurrence", obj=nc, after=payload
        )
        record_event(actor=actor, action="capa.possible_recurrence", obj=capa, after=payload)
        marks.append((row, capa))
    _record_notices(marks, actor)
    return [row for row, _capa in marks]


# ------------------------------------------------------------------------------ the decision


@acting_change
@history.change(reason_field="note", propagate_reason=True)
def decide(*, actor, mark, expected_revision, decision, note):
    """Record once whether a possible recurrence is one (the CAPA's owner or a supervisor), with
    a note. The CAPA is locked first, then the mark."""
    from . import services as nc_services

    require_staff(actor)
    lock_enabled(MODULE)
    capa_id = (
        PossibleRecurrence.objects.filter(pk=getattr(mark, "pk", mark))
        .values_list("watch__capa_id", flat=True)
        .first()
    )
    if capa_id is None:
        raise Http404("No such possible recurrence.")
    capa = Capa.objects.select_for_update().get(pk=capa_id)
    row = (
        PossibleRecurrence.objects.select_for_update()
        .select_related("nonconformance")
        .get(pk=getattr(mark, "pk", mark))
    )
    actor = nc_services._current_actor(actor)
    if not row.is_waiting:
        raise ValidationError(DECIDED)
    if expected_revision is None or row.revision != expected_revision:
        raise ValidationError(STALE)
    if not can_decide(actor, capa):
        raise PermissionDenied(DECIDER)
    if decision not in RecurrenceDecision.values:
        raise ValidationError({"decision": "Choose whether it is a recurrence."})
    note = nc_services._text(note, "note", "A note", NOTE_LIMIT)
    history.track("capa", capa)
    history.track("nc", row.nonconformance)
    row.decision, row.decision_note = decision, note
    row.decided_by, row.decided_at = actor, timezone.now()
    row.revision += 1
    row.save()
    nc = row.nonconformance
    payload = {
        "possible_recurrence_id": row.pk,
        "capa_id": capa.pk,
        "capa_number": capa.number,
        "nonconformance_id": nc.pk,
        "nonconformance_number": nc.number,
        "decision": decision,
    }
    record_event(
        actor=actor,
        action="nonconformance.recurrence_decided",
        obj=nc,
        before={"decision": ""},
        after=payload,
        reason=note,
    )
    record_event(
        actor=actor,
        action="capa.recurrence_decided",
        obj=capa,
        before={"decision": ""},
        after=payload,
        reason=note,
    )
    return row


# ------------------------------------------------------------------------------ the period


def clean_days(value):
    """A watch period as saved: None (no watch) or a whole number of days within WATCH_LIMITS."""
    if value in (None, ""):
        return None
    low, high = WATCH_LIMITS
    if type(value) is not int or not low <= value <= high:
        raise ValidationError(
            {"recurrence_watch_days": f"Enter {low} to {high} days, or leave it empty."}
        )
    return value


# ------------------------------------------------------------------------------ the notice


def _owner_to_tell(capa, actor):
    """`capa`'s owner as it stands, read again here (marking holds the watches' lock, which a
    change of the CAPA's owner holds exclusively, so it stands until the mark commits), when an
    active staff account with an address who wants notices, other than `actor` and automated
    accounts. None otherwise."""
    from accounts.models import User
    from accounts.roles import ROLES, has_role
    from desk.notifications import wants_notices
    from jobs.actor import system_account_ids

    owner_id = Capa.objects.filter(pk=capa.pk).values_list("owner_id", flat=True).first()
    if owner_id is None or owner_id in {actor.pk, *system_account_ids()}:
        return None
    person = (
        User.objects.filter(pk=owner_id, is_active=True, client_id__isnull=True)
        .exclude(email="")
        .first()
    )
    if person is None or not has_role(person, *ROLES) or not wants_notices(person):
        return None
    return person


def _record_notices(marks, actor):
    from jobs import outbox

    notices = []
    for row, capa in marks:
        person = _owner_to_tell(capa, actor)
        if person is None:
            continue
        notices.append(
            outbox.record(
                recipient=person,
                topic=TOPIC,
                object_id=row.pk,
                reference=capa.number,
                events=[EVENT],
            )
        )
    if notices:
        outbox.send_after_commit([notice.pk for notice in notices])


def capa_of_notice(notice):
    """The id of the CAPA a recurrence notice is about, or None (jobs.selectors)."""
    return (
        PossibleRecurrence.objects.filter(pk=notice.object_id)
        .values_list("watch__capa_id", flat=True)
        .first()
    )


def prepare_recurrence_notice(notice):
    """At each sending attempt (jobs.outbox): None when the notice no longer applies (the module is
    off, the mark is gone or decided, or the recipient is no longer the CAPA's owner and an active
    staff account with an address who wants notices); otherwise the notice, naming the two
    numbers only, with a link to the CAPA's page. The module's switch, the mark, the CAPA, the
    recipient's account and roles are held until the notice is sent; one someone is changing
    leaves it for a later attempt."""
    from django.template.loader import render_to_string
    from django.urls import reverse

    from accounts.models import User
    from accounts.roles import ROLES, held_roles
    from desk import notifications
    from jobs.actor import is_system_account
    from jobs.locks import share_lock
    from jobs.outbox import Prepared

    try:
        lock_enabled(MODULE)
    except ModuleOff:
        return None
    if not share_lock(PossibleRecurrence, [notice.object_id]):
        return None
    row = (
        PossibleRecurrence.objects.filter(pk=notice.object_id)
        .values_list("decision", "watch__capa_id", "nonconformance_id")
        .first()
    )
    if row is None or row[0]:
        return None
    _decision, capa_id, nc_id = row
    share_lock(Capa, [capa_id], nowait=True)
    capa = Capa.objects.filter(pk=capa_id).first()
    if capa is None or capa.owner_id != notice.recipient_id:
        return None
    share_lock(User, [notice.recipient_id], nowait=True)
    person = (
        User.objects.filter(pk=notice.recipient_id, is_active=True, client_id__isnull=True)
        .exclude(email="")
        .first()
    )
    if person is None or is_system_account(person):
        return None
    roles = held_roles(person, nowait=True, mode="key share")
    if not roles.intersection(ROLES) or not notifications.wants_notices(person):
        return None
    number = Nonconformance.objects.filter(pk=nc_id).values_list("number", flat=True).first()
    path = reverse("nonconformance:capa-detail", args=[capa.pk])
    context = {
        "number": capa.number,
        "nc_number": number or "",
        "event_phrase": PHRASE,
        "lab_name": notifications.lab_name(),
        "sign_in_url": notifications.sign_in_url(path),
    }
    subject = " ".join(render_to_string(SUBJECT_TEMPLATE, context).split())
    body = render_to_string(BODY_TEMPLATE, context)
    return Prepared(to=person.email, subject=subject, body=body, event=EVENT)
