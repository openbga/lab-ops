"""The portal home's ticket queues and the filters they share with Tickets."""

import logging
from dataclasses import dataclass
from functools import partial

from django.db import transaction
from django.db.models import (
    BigIntegerField,
    Case,
    CharField,
    Count,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
    Window,
)
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast, Extract
from django.urls import reverse
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core.lists import list_rows
from core.models import AccessCapacity, AccessKind, AccessRecord
from jobs.models import JobSettings
from teams.models import Team

from .lists import needs_review
from .local_days import after_days, local_day
from .models import AuthorCapacity, EntryKind, RequestEntry, Status
from .portal_forms import CLIENT_STATUS, OPEN_STATUSES, PortalRequestFilter
from .portal_scope import portal_requests
from .visibility import client_visible

logger = logging.getLogger(__name__)


def ordered_for_queue(queryset):
    """Waiting for you, other open, resolved, then closed; newest updates first within each."""
    rank = Case(
        When(status=Status.WAITING_CLIENT, then=Value(0)),
        When(status__in=OPEN_STATUSES, then=Value(1)),
        When(status=Status.RESOLVED, then=Value(2)),
        default=Value(3),
        output_field=IntegerField(),
    )
    tone = Case(
        *(When(status=code, then=Value(pair[1])) for code, pair in CLIENT_STATUS.items()),
        default=Value("neutral"),
        output_field=CharField(),
    )
    return queryset.annotate(
        queue=rank * 10_000_000_000 - Extract("updated_at", "epoch"),
        client_status_tone=tone,
    )


def _laboratory_replies():
    return client_visible(
        RequestEntry.objects.filter(
            request_id=OuterRef("pk"), author_capacity=AuthorCapacity.LABORATORY
        )
    ).order_by("-created_at", "-pk")


def _reply_activity(queryset, user):
    """One definition for the list marker and the home page's filtered count."""
    last_open = AccessRecord.objects.filter(
        ticket_id=OuterRef("pk"),
        account_id=user.pk,
        capacity=AccessCapacity.CLIENT,
        kind=AccessKind.TICKET,
    ).order_by("-occurred_at")
    return (
        queryset.alias(latest_reply=Subquery(_laboratory_replies().values("created_at")[:1]))
        .alias(last_open=Subquery(last_open.values("occurred_at")[:1]))
        .alias(
            unread=Q(latest_reply__isnull=False)
            & (Q(last_open__isnull=True) | Q(latest_reply__gt=F("last_open")))
        )
    )


def _refine(queryset, cleaned, *, user):
    status = cleaned.get("status")
    if status == "active":
        queryset = queryset.filter(status__in=OPEN_STATUSES)
    elif status:
        queryset = queryset.filter(status=status)
    if cleaned.get("replies") == "new":
        queryset = queryset.filter(unread=True)
    if cleaned.get("approval") == "mine":
        from clients.approvers import awaiting_decision

        queryset = queryset.filter(pk__in=awaiting_decision(user).values("pk"))
    return queryset


def ticket_list_query(user):
    return {
        "queryset": _reply_activity(portal_requests(user), user),
        "form_class": PortalRequestFilter,
        "search_fields": ("number", "subject", "client_reference"),
        "filter_fields": {},
        "refine": partial(_refine, user=user),
    }


def _reply_previews(queryset, limit):
    rows = list(
        queryset.annotate(
            new_reply_at=F("latest_reply"),
            reply_id=Subquery(_laboratory_replies().values("pk")[:1]),
        )
        .order_by("-new_reply_at", "-reply_id")
        .only("number", "subject")[:limit]
    )
    if not rows:
        return rows
    # Creation and each reassignment record the team's id in the ticket's immutable timeline.
    # The entry's team is the last assignment before it, even if another team now owns the ticket.
    prior_assignment = (
        RequestEntry.objects.filter(
            request_id=OuterRef("request_id"),
            pk__lt=OuterRef("pk"),
            kind=EntryKind.EVENT,
            event_action__in=("created", "assigned"),
            event_data__team_id__isnull=False,
        )
        .order_by("-pk")
        .annotate(recorded_team=Cast(KeyTextTransform("team_id", "event_data"), BigIntegerField()))
        .values("recorded_team")[:1]
    )
    team = Team.objects.filter(pk=OuterRef("team_at_reply")).values("name")[:1]
    reply_teams = dict(
        RequestEntry.objects.filter(pk__in=[row.reply_id for row in rows])
        .alias(team_at_reply=Subquery(prior_assignment))
        .annotate(team_name=Subquery(team))
        .values_list("pk", "team_name")
    )
    for row in rows:
        row.reply_team = reply_teams[row.reply_id] or gettext("The laboratory")
    return rows


def _open_previews(queryset, limit):
    return list(
        ordered_for_queue(queryset)
        .only("number", "subject", "status", "updated_at")
        .order_by("queue", "pk")[:limit]
    )


def _resolved_previews(queryset, limit):
    days = (
        JobSettings.objects.filter(pk=1).values_list("close_resolved_after_days", flat=True).first()
    )
    queryset = queryset.annotate(resolved_day=local_day("resolved_at"))
    if days:
        queryset = queryset.annotate(
            auto_close_day=Case(
                When(needs_review(), then=None),
                default=local_day(after_days("resolved_at", days)),
            )
        )
    return list(
        queryset.only("number", "subject", "resolved_at").order_by("-resolved_at", "-pk")[:limit]
    )


@dataclass(frozen=True)
class QueueDefinition:
    key: str
    title: str
    anchor: str
    filters: dict
    preview: object = None
    limit: int = 0


QUEUES = (
    QueueDefinition(
        "waiting", _("Waiting for you"), "portal-waiting", {"status": Status.WAITING_CLIENT}
    ),
    QueueDefinition("decisions", _("Needs my decision"), "portal-decisions", {"approval": "mine"}),
    QueueDefinition(
        "new_replies",
        _("New replies from the laboratory"),
        "portal-new-replies-heading",
        {"replies": "new"},
        _reply_previews,
        5,
    ),
    QueueDefinition(
        "open",
        _("Open tickets"),
        "portal-requests-heading",
        {"status": "active"},
        _open_previews,
        10,
    ),
    QueueDefinition(
        "resolved",
        _("Resolved tickets"),
        "portal-resolved-heading",
        {"status": Status.RESOLVED},
        _resolved_previews,
        10,
    ),
)


@dataclass(frozen=True)
class TicketQueue:
    queue: QueueDefinition
    url: str
    count: int | None
    rows: list

    @property
    def failed(self):
        return self.count is None


def _read_queue(queue, query):
    url = reverse("portal:request-list", query=queue.filters)
    rows = []
    try:
        # One failing queue does not abort the rest of the reading.
        with transaction.atomic():
            tickets = list_rows(queue.filters, **query)
            if queue.preview is None:
                count = tickets.count()
            else:
                rows = queue.preview(tickets.annotate(total=Window(Count("pk"))), queue.limit)
                count = rows[0].total if rows else 0
    except Exception as exc:  # A failed queue must not bring down the others.
        logger.warning("Portal queue %s could not be read (%s)", queue.key, type(exc).__name__)
        return TicketQueue(queue, url, None, [])
    return TicketQueue(queue, url, count, rows)


def home_queues(user):
    query = ticket_list_query(user)
    return {queue.key: _read_queue(queue, query) for queue in QUEUES}
