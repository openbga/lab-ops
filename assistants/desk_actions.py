"""Single-ticket changes inside an authorized connection's receipt transaction."""

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from desk import services
from desk.models import EntryKind, ServiceRequest
from desk.selectors import locked_in_scope

from .schema import Unavailable


def tickets(user):
    return services.assistant_requests(user)


def locked_ticket(user, ticket_id):
    """Recheck a saved result under the same ticket and category locks as a change."""
    try:
        ticket = locked_in_scope(tickets(user), ticket_id)
        services.settle_assistant(user, ticket)
    except ServiceRequest.DoesNotExist, PermissionDenied:
        raise Unavailable() from None
    return ticket


@transaction.atomic
@sensitive_variables()
def _change(context, args, *, kind):
    user = context.user
    if not context.connection_id or (user.client_id is not None) != (kind == EntryKind.REPLY):
        raise Unavailable()
    try:
        # Only locate the ticket here. Take must lock membership before the ticket.
        number = args["number"].upper()
        ticket = tickets(user).only("pk").get(number=number)
        change = {
            "actor": user,
            "request": ticket,
            "expected_revision": args["expected_revision"],
            "assistant_connection_id": context.connection_id,
        }
        if kind is None:
            ticket, entry = services.take(**change)
        else:
            entry = services.add_entry(**change, kind=kind, body=args["body"])
            ticket = entry.request
        # A rule may have changed the responsible team during the service call.
        if not tickets(user).filter(pk=ticket.pk, number=number).exists():
            raise Unavailable()
    except ServiceRequest.DoesNotExist, PermissionDenied:
        raise Unavailable() from None
    return ticket, entry


@sensitive_variables()
def add_internal_note(context, args):
    return _change(context, args, kind=EntryKind.NOTE)


@sensitive_variables()
def take_ticket(context, args):
    return _change(context, args, kind=None)


@sensitive_variables()
def portal_reply(context, args):
    return _change(context, args, kind=EntryKind.REPLY)
