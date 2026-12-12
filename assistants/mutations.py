"""Apply one approved ticket action or return its original, still visible result."""

import hashlib
import json

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.acting import scope

from .models import ActionReceipt, DeskAction, Disclosure, Group
from .schema import Result, Unavailable


def _transaction_id():
    with transaction.get_connection().cursor() as cursor:
        cursor.execute("SELECT pg_current_xact_id()::text")
        return cursor.fetchone()[0]


def authorize_actions(connection, policy):
    """Called only by authorize_call after checking the token and locking the grant.

    The registry narrows the choice further by audience and current permissions.
    Bind the approval to this transaction and its enclosing savepoints. Rolling
    back a savepoint can release locks even when the transaction id stays the same.
    """
    actions = frozenset(policy.actions).intersection(connection.tools, DeskAction.values)
    if actions and Group.TICKETS in policy.groups and Disclosure.FACTS in connection.classes:
        connection._action_grant = (
            _transaction_id(),
            tuple(transaction.get_connection().savepoint_ids),
            connection.pk,
            connection.user,
            actions,
        )


def _require_grant(connection, tool, context):
    grant = getattr(connection, "_action_grant", None)
    if not grant:
        raise Unavailable()
    xid, savepoints, pk, actor, actions = grant
    db = transaction.get_connection()
    if not (
        db.in_atomic_block
        and tuple(db.savepoint_ids[: len(savepoints)]) == savepoints
        and pk == context.connection_id == connection.pk
        and actor is context.user
        and tool.action
        and tool.name in actions
        and tool.name in context.tools
        and xid == _transaction_id()
    ):
        raise Unavailable()
    del connection._action_grant


@sensitive_variables()
def _digest(payload, secret):
    return salted_hmac(
        "assistants.desk-action", payload, secret=secret, algorithm="sha256"
    ).hexdigest()


@sensitive_variables()
def execute(connection, tool, context, args):
    """The connection lock serializes retries through the commit of the call history."""
    from .desk_actions import locked_ticket

    _require_grant(connection, tool, context)
    # The lookup survives a signing key change. If an old secret is no longer
    # available, the key remains spent and the retry is refused.
    key = f"{connection.pk}:{args['idempotency_key']}"
    key_digest = hashlib.sha256(key.encode("ascii")).hexdigest()
    payload = json.dumps([connection.pk, tool.name, args], sort_keys=True, separators=(",", ":"))
    receipt = ActionReceipt.objects.filter(connection=connection, key_digest=key_digest).first()
    if receipt is not None:
        if not any(
            constant_time_compare(receipt.request_digest, _digest(payload, secret))
            for secret in (settings.SECRET_KEY, *settings.SECRET_KEY_FALLBACKS)
        ):
            raise ValidationError("This key has already been used.", code="key_reuse")
        ticket = locked_ticket(context.user, receipt.ticket_id)
    else:
        # The service holds the ticket after the actor and any assignment locks.
        change = {k: v for k, v in args.items() if k != "idempotency_key"}
        with scope([context.user]):
            ticket, entry = tool.handler(context, change)
        receipt = ActionReceipt.objects.create(
            connection=connection,
            operation=tool.name,
            key_digest=key_digest,
            request_digest=_digest(payload, settings.SECRET_KEY),
            ticket=ticket,
            revision=ticket.revision,
            entry=entry,
        )

    url = (
        context.url("portal:request-detail", ticket.number)
        if context.user.client_id is not None
        else context.url("desk:request-detail", ticket.pk)
    )
    return Result(
        {"number": ticket.number, "revision": receipt.revision, "url": url},
        record=ticket,
        ticket=ticket,
    )
