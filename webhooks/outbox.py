"""Record minimal notices in the same transaction as the change that caused them."""

from django.db import transaction

from inbound.services import SYSTEM_KINDS, machine_account

from . import destinations
from .models import Delivery, Event, Subscription


def candidates(event):
    receivers = destinations.configured()
    if not receivers:
        return Subscription.objects.none()
    return Subscription.objects.select_related("connection__system", "connection__account").filter(
        events__contains=[event],
        destination__in=[row.destination for row in receivers],
        connection__system__is_active=True,
        connection__system__kind__in=SYSTEM_KINDS,
    )


def record_all(*, event, record, subscriptions):
    """Call only with subscriptions in scope for this record at the transition."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Record webhook deliveries with the originating change.")
    if event == Event.NC:
        target = {"nonconformance": record, "status_code": record.status}
    elif event == Event.CAPA:
        target = {"capa": record, "status_code": record.status}
    else:
        target = {"ticket": record}

    eligible = {}
    pending = []
    for sub in subscriptions:
        if not destinations.current(sub):
            continue
        if sub.connection_id not in eligible:
            eligible[sub.connection_id] = machine_account(sub.connection.account)
        if eligible[sub.connection_id]:
            pending.append(
                Delivery(
                    subscription=sub,
                    subscription_revision=sub.revision,
                    event=event,
                    number=record.number,
                    revision=record.revision,
                    **target,
                )
            )
    # The unique event key also covers a CAPA reached through multiple links.
    Delivery.objects.bulk_create(pending, ignore_conflicts=True)
