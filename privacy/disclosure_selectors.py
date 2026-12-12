"""All disclosure reads start from ordinary tickets the current worker may still read."""

from django.db.models import Count, Exists, F, Max, OuterRef, Subquery
from django.db.models.functions import Coalesce

from links.models import LinkAttachment

from .disclosure_models import Disclosure
from .selectors import tickets


def _people():
    return LinkAttachment.objects.filter(
        is_person=True, link__is_person=True, removed_at=None, request__isnull=False
    )


def current_person(user, ticket_id):
    return (
        _people()
        .filter(request_id=ticket_id, request__in=tickets(user))
        .select_related("link__system")
        .defer("link__identifier")
        .first()
    )


def disclosure_log(user):
    latest = Disclosure.objects.filter(ticket_id=OuterRef("pk"), replacement=None)
    totals = latest.order_by().values("ticket_id").annotate(n=Count("pk"), day=Max("disclosed_on"))
    return (
        tickets(user)
        .select_related("team")
        .annotate(
            disclosure_count=Coalesce(Subquery(totals.values("n")), 0),
            latest_disclosure=Subquery(totals.values("day")),
            has_person=Exists(_people().filter(request_id=OuterRef("pk"))),
            has_disclosures=Exists(latest),
        )
    )


def history(user, ticket_id):
    return (
        Disclosure.objects.filter(ticket_id=ticket_id, ticket__in=tickets(user))
        .select_related("actor", "person__link__system", "replacement")
        .defer("person__link__identifier")
    )


def accounting_rows(user, link_id, start, end):
    """One SQL reading of the current versions, accessible tickets and matching attachments."""
    return (
        Disclosure.objects.filter(
            ticket__in=tickets(user),
            person__in=_people().filter(link_id=link_id),
            person__request_id=F("ticket_id"),
            replacement=None,
            disclosed_on__range=(start, end),
        )
        .order_by("disclosed_on", "pk")
        .values_list(
            "disclosed_on", "recipient", "address", "description", "purpose", "request_reference"
        )
    )
