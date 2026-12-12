"""Ticket events use the connected system's current ticket scope at both ends."""

from clients.models import Client, ClientSite
from desk.models import ServiceRequest, Status
from inbound.services import tickets
from jobs.locks import share_lock
from taxonomy.models import RequestCategory

from . import outbox
from .models import Event


def opened(ticket):
    _record(ticket, Event.OPENED)


def status_changed(ticket):
    _record(ticket, Event.CLOSED if ticket.status == Status.CLOSED else Event.STATUS)


def _record(ticket, event):
    if not ticket.site_id:
        return
    # Filter by the site grant first. Several receivers can share one connection,
    # so apply the full inbound predicate once per system.
    allowed = {}
    subscriptions = []
    for sub in outbox.candidates(event).filter(connection__sites=ticket.site_id):
        if sub.connection_id not in allowed:
            allowed[sub.connection_id] = tickets(sub.connection).filter(pk=ticket.pk).exists()
        if allowed[sub.connection_id]:
            subscriptions.append(sub)
    if subscriptions:
        outbox.record_all(event=event, record=ticket, subscriptions=subscriptions)


def permitted(delivery):
    """The sender holds the connection gate. Hold the other scope rows through delivery."""
    if not share_lock(ServiceRequest, [delivery.ticket_id], nowait=True):
        return False
    scope = tickets(delivery.subscription.connection).filter(
        pk=delivery.ticket_id, number=delivery.number
    )
    scope_ids = scope.values_list("category_id", "client_id", "site_id").first()
    if scope_ids is None:
        return False
    category, client, site = scope_ids
    share_lock(RequestCategory, [category], nowait=True)
    share_lock(Client, [client], nowait=True)
    share_lock(ClientSite, [site], nowait=True)
    # One of these rows may have changed between the lookup and its lock.
    return scope.exists()
