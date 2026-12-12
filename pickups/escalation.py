"""Record a missed pickup once, and notify staff while it still needs a decision."""

from collections import Counter

from django.db import OperationalError, connection, transaction
from django.db.models import OuterRef, Q, Subquery
from django.db.models.functions import Coalesce

from accounts.acting import try_hold_access
from accounts.models import User
from desk import notifications
from desk.models import ServiceRequest
from desk.services import record_related_event
from jobs import outbox
from jobs.actor import system_account
from jobs.locks import is_lock_unavailable, share_lock
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership

from .models import Escalation, Occurrence, Outcome, PickupStatus
from .outcomes import is_missed, latest_outcome

TOPIC = "pickups.missed"
EVENT = "pickup_missed"


def _due(now):
    """Skip on-time decisions in SQL. A correction can put a pickup back in this sweep."""
    latest = (
        Outcome.objects.filter(occurrence_id=OuterRef("pk"))
        .annotate(missed=Q(status=PickupStatus.PENDING) | Q(created_at__gte=OuterRef("ends_at")))
        .order_by("-revision")
    )
    return Occurrence.objects.filter(
        Coalesce(Subquery(latest.values("missed")[:1]), True),
        ends_at__lte=now,
        escalation__isnull=True,
    )


def escalate_missed(now):
    counts = Counter(missed=0, notices=0)
    actor = None
    due = _due(now).order_by("pk").values_list("pk", "ticket_id")
    for occurrence_id, ticket_id in due.iterator(chunk_size=500):
        actor = actor or system_account(nowait=True)
        if actor is None:
            counts["busy"] += due.count()
            break
        try:
            counts.update(_escalate(occurrence_id, ticket_id, actor, now))
        except outbox.BusyRecipient:
            counts["busy"] += 1
        except OperationalError as exc:
            if not is_lock_unavailable(exc):
                raise
            counts["busy"] += 1
    return dict(counts)


def _recipients(ticket):
    """Hold responsibility and access as in service_levels.jobs, without waiting for edits."""
    share_lock(RequestCategory, [ticket.category_id], nowait=True)
    share_lock(Team, [ticket.team_id], nowait=True, mode="key share")
    members = TeamMembership.objects.filter(team_id=ticket.team_id)
    share_lock(TeamMembership, members.values_list("pk", flat=True), nowait=True, mode="key share")
    candidates = [pk for pk, _role in notifications.breach_roles(ticket)]
    if not (try_hold_access(candidates) and notifications.try_hold_notice_settings(candidates)):
        raise outbox.BusyRecipient
    share_lock(User, candidates, nowait=True, mode="key share")
    return notifications.breach_recipients(ticket)


@transaction.atomic
def _escalate(occurrence_id, ticket_id, actor, now):
    # Outcome changes lock the ticket first too. Read the decision again after both locks.
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '500ms'")
    ticket = ServiceRequest.objects.select_for_update(nowait=True).get(pk=ticket_id)
    occurrence = Occurrence.objects.select_for_update(nowait=True).get(
        pk=occurrence_id, ticket=ticket
    )
    if Escalation.objects.filter(occurrence=occurrence).exists():
        return {}
    latest = latest_outcome(occurrence)
    if not is_missed(occurrence, latest, now):
        return {}

    share_lock(User, [actor.pk], nowait=True, mode="key share")
    # A late decision before the job ran leaves a missed window but nothing to chase.
    pending = latest is None or latest.status == PickupStatus.PENDING
    recipients = _recipients(ticket) if pending else []
    Escalation.objects.create(occurrence=occurrence, actor=actor, recipient_count=len(recipients))
    notices = [
        outbox.record(
            recipient=user,
            topic=TOPIC,
            object_id=ticket.pk,
            reference=ticket.number,
            events=[EVENT],
            data={"occurrence_id": occurrence.pk},
        )
        for user, _role in recipients
    ]
    record_related_event(
        actor=actor,
        request=ticket,
        action=EVENT,
        occurrence_id=occurrence.pk,
        recipient_count=len(notices),
    )
    outbox.send_after_commit([notice.pk for notice in notices])
    return {"missed": 1, "notices": len(notices)}


def prepare_notice(notice):
    """The shared ticket lock holds the pickup decision stable through the send."""
    if notice.topic != TOPIC or notice.events != [EVENT]:
        return None
    ticket, user, roles = notifications.hold_ticket_notice(notice, "breach")
    if ticket is None or notice.reference != ticket.number:
        return None
    if not notifications.try_hold_notice_settings([user.pk]):
        raise outbox.BusyRecipient
    occurrence = (
        Occurrence.objects.only("pk")
        .filter(ticket=ticket, escalation__recipient_count__gt=0)
        .first()
    )
    if occurrence is None or notice.data != {"occurrence_id": occurrence.pk}:
        return None
    latest = latest_outcome(occurrence)
    if latest is not None and latest.status != PickupStatus.PENDING:
        return None
    if user.pk not in {pk for pk, _role in notifications.breach_roles(ticket)}:
        return None
    if not notifications.staff_recipient(user, ticket, roles):
        return None
    return notifications.prepared(
        user=user, number=ticket.number, request_id=ticket.pk, event=EVENT, portal=False
    )
