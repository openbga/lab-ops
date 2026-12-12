"""Read private records only in the current worker's ordinary ticket scope."""

from django.db.models import Exists, OuterRef, Q

from accounts.roles import require_role
from desk.models import EntryKind, RequestEntry
from desk.selectors import staff_requests

from .models import CheckMethod, PrivacyRequest, RequestKind, RequestPeriod, Verification
from .permissions import require_setup_reader, require_worker


def tickets(user):
    return staff_requests(require_worker(user))


def request_tickets(user):
    """Include eligible tickets awaiting registration and all recorded requests."""
    registered = PrivacyRequest.objects.filter(ticket_id=OuterRef("pk"))
    eligible = Q(
        category__preset="privacy",
        category__is_restricted=True,
        category__client_may_raise=False,
        category__parent__preset="privacy",
        category__parent__key="privacy-requests",
        category__key__in=[f"privacy-{kind}" for kind in RequestKind],
    )
    return tickets(user).filter(eligible | Exists(registered)).select_related("category__parent")


def contacts(user, ticket_id):
    return RequestEntry.objects.filter(
        request__in=tickets(user), request_id=ticket_id, kind=EntryKind.CONTACT
    ).order_by("-created_at", "-pk")


def _requests(user):
    return PrivacyRequest.objects.filter(ticket__in=tickets(user)).select_related(
        "ticket", "actor", "decided_by"
    )


def requests(user):
    later = PrivacyRequest.objects.filter(
        ticket_id=OuterRef("ticket_id"), revision__gt=OuterRef("revision")
    )
    return _requests(user).filter(~Exists(later))


def history(user, ticket_id):
    return _requests(user).filter(ticket_id=ticket_id).order_by("-revision")


def verifications(user, ticket_id):
    return Verification.objects.filter(
        ticket_id=ticket_id, ticket__in=tickets(user)
    ).select_related("contact", "actor", "identity", "authority", "replacement")


def methods(user, *, kind=None, include_inactive=False):
    current = require_setup_reader(user)
    options = CheckMethod.objects.all()
    if include_inactive:
        require_role(current, "admin")
    else:
        options = options.filter(is_active=True)
    if kind is not None:
        options = options.filter(kind=kind)
    return options


def periods(user):
    require_setup_reader(user)
    return RequestPeriod.objects.order_by("kind", "-revision").distinct("kind")
