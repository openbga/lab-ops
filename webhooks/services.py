"""Administrator approval of an exact receiver and set of events."""

import hashlib

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.acting import hold_actor, share_access
from core.audit import record_event
from inbound.models import Connection
from inbound.services import can_manage, eligible, lock_system, machine_account

from .destinations import destinations
from .models import Event, Subscription


def _approval(subscription):
    return {
        "system_id": subscription.connection.system_id,
        "destination": subscription.destination,
        "url_digest": hashlib.sha256(subscription.url.encode()).hexdigest(),
        "events": subscription.events,
        "revision": subscription.revision,
    }


@transaction.atomic
def configure(
    *, actor, connection_id, destination, events, expected_revision, expected_url, reason
):
    actor = hold_actor(actor)
    if actor is None or not can_manage(actor):
        raise PermissionDenied
    reason = (reason or "").strip()
    if not reason or len(reason) > 500:
        raise ValidationError({"reason": "Give a reason of up to 500 characters."})
    if not isinstance(events, (list, tuple)) or any(event not in Event.values for event in events):
        raise ValidationError({"events": "Choose only listed events."})
    events = [event for event in Event.values if event in events]

    # The system gate also serializes two first approvals when there is no row to lock.
    system_id, account_id = Connection.objects.values_list("system_id", "account_id").get(
        pk=connection_id
    )
    if events:
        share_access([account_id])
    lock_system(system_id)
    connection = Connection.objects.select_related("system", "account").get(pk=connection_id)
    subscription = connection.subscriptions.filter(destination=destination).first()
    revision = subscription.revision if subscription else 0
    if expected_revision != revision:
        raise ValidationError("The subscription changed. Reload and review its settings.")

    if events:
        if not eligible(connection.system) or not machine_account(connection.account):
            raise ValidationError("This connection is no longer available for webhooks.")
        url = destinations(connection.system.key).get(destination)
        if not url or url != expected_url:
            raise ValidationError("The receiver changed. Reload and review its address.")
    else:
        # Stopping is always allowed, even after the address or connection was withdrawn.
        if not subscription:
            raise ValidationError({"events": "Choose at least one event."})
        url = subscription.url

    if subscription:
        if subscription.events == events and subscription.url == url:
            raise ValidationError("Change at least one setting before saving.")
        before = _approval(subscription)
        subscription.url = url
        subscription.events = events
        subscription.revision += 1
        subscription.changed_at = timezone.now()
        subscription.changed_by = actor
        subscription.save(update_fields=["url", "events", "revision", "changed_at", "changed_by"])
    else:
        before = {}
        subscription = Subscription.objects.create(
            connection=connection, destination=destination, url=url, events=events, changed_by=actor
        )
    record_event(
        actor=actor,
        action="webhooks.configured",
        obj=subscription,
        before=before,
        after=_approval(subscription),
        reason=reason,
    )
    return subscription
