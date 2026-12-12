"""Short-lived staff context. Only an attachment's API event survives replacement or expiry."""

from datetime import timedelta

from django.db.models import F
from django.utils import timezone

from .models import TicketSnapshot
from .services import SYSTEM_KINDS


def replace(attachment, connection, values):
    if not values:
        TicketSnapshot.objects.filter(attachment=attachment).delete()
        return
    now = timezone.now()
    TicketSnapshot.objects.update_or_create(
        attachment=attachment,
        defaults={
            "received_at": now,
            "expires_at": now + timedelta(days=connection.snapshot_days),
            "values": values,
        },
    )


def visible_on(ticket):
    """Current non-person links on an already authorized staff ticket, in panel order."""
    rows = (
        TicketSnapshot.objects.filter(
            attachment__request=ticket,
            attachment__request__client__is_active=True,
            attachment__request__site__is_active=True,
            attachment__request__site__client_id=F("attachment__request__client_id"),
            attachment__request__category__is_active=True,
            attachment__request__category__is_restricted=False,
            attachment__request__category__parent__isnull=False,
            attachment__link__system__inbound_connection__clients=F(
                "attachment__request__client_id"
            ),
            attachment__link__system__inbound_connection__sites=F("attachment__request__site_id"),
            attachment__link__system__inbound_connection__categories=F(
                "attachment__request__category_id"
            ),
            attachment__removed_at__isnull=True,
            attachment__is_person=False,
            attachment__link__is_person=False,
            attachment__link__system__is_active=True,
            attachment__link__system__kind__in=SYSTEM_KINDS,
            expires_at__gt=timezone.now(),
        )
        .order_by("attachment__added_at", "attachment_id")
        .values_list(
            "attachment__link__display_label",
            "attachment__link__system__name",
            "attachment__link__system__inbound_connection__snapshot_keys",
            "received_at",
            "expires_at",
            "values",
        )
    )
    visible = []
    for label, system, allowed, received, expires, values in rows:
        fields = [(key, values[key]) for key in allowed or () if key in values]
        if fields:
            visible.append((label, system, received, expires, fields))
    return visible


def delete_expired(*, now=None):
    count, _ = TicketSnapshot.objects.filter(expires_at__lte=now or timezone.now()).delete()
    return count


def remove_snapshots(now=None):
    """Remove expired values. Link history never includes the values themselves."""
    return {"snapshots_removed": delete_expired(now=now)}
