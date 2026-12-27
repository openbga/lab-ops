"""Staff notices for ticket rules. Keep only the revision id in the outbox.

The revision fixes which audiences the administrator chose. Resolve them against the
ticket after routing, and again for the original recipient at each delivery attempt.
"""

from django.core.exceptions import PermissionDenied
from django.db.models import Q

from accounts.models import User
from clients.models import Client
from desk import notifications
from jobs import outbox
from jobs.locks import share_lock

from .actor import is_rule_account
from .models import RuleRevision

TOPIC = "routing.rule"
EVENT = "rule_matched"


def _selection(request, choices):
    """The union includes a lead among members and a person only once across all choices."""
    ids = [int(value[6:]) for value in choices if value.startswith("staff:")]
    if "assignee" in choices and request.assignee_id:
        ids.append(request.assignee_id)
    selected = Q(pk__in=ids)
    if "members" in choices:
        selected |= Q(team_memberships__team_id=request.team_id)
    elif "leads" in choices:
        selected |= Q(team_memberships__team_id=request.team_id, team_memberships__is_lead=True)
    if "owner" in choices and request.client_id:
        selected |= Q(owned_clients__pk=request.client_id)
    return selected


def tell(*, request, revision, actor):
    """Record the rule's notices in the transaction that applies its actions."""
    if not is_rule_account(actor):
        raise PermissionDenied
    recipients = notifications.staff_recipients(request).filter(
        _selection(request, revision.notify)
    )
    notices = [
        outbox.record(
            recipient=user,
            topic=TOPIC,
            object_id=request.pk,
            reference=request.number,
            events=[EVENT],
            data={"revision": revision.pk},
        )
        for user in recipients.distinct().order_by("pk")
    ]
    outbox.send_after_commit(n.pk for n in notices)
    return len(notices)


def prepare(notice):
    """Reuse the ticket outbox's staff locks. An owner selection also rests on the
    organization's row. A concurrent owner change leaves the notice for a later attempt."""
    request, user, roles = notifications.hold_ticket_notice(notice, "staff")
    if request is None or not notifications.staff_recipient(user, request, roles):
        return None
    choices = (
        RuleRevision.objects.filter(pk=notice.data.get("revision"))
        .values_list("notify", flat=True)
        .first()
    )
    if not choices:
        return None
    if "owner" in choices:
        share_lock(Client, [request.client_id], nowait=True)
    if not User.objects.filter(_selection(request, choices), pk=user.pk).exists():
        return None
    return notifications.prepared(
        user=user, number=request.number, request_id=request.pk, event=EVENT, portal=False
    )
