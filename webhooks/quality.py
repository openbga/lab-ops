"""Status notices belong only to the system that opened a nonconformance."""

from django.db.models import Exists, OuterRef

from core.modules import ModuleOff, lock_enabled
from jobs.locks import share_lock
from nonconformance.models import Capa, ExternalOrigin, Nonconformance

from . import outbox
from .models import Event


def _origins(event, pk, number):
    # The first reference remains the origin even if removed from the current links.
    if event == Event.NC:
        return ExternalOrigin.objects.filter(nonconformance_id=pk, nonconformance__number=number)
    return ExternalOrigin.objects.filter(
        nonconformance__capa_links__capa_id=pk,
        nonconformance__capa_links__capa__number=number,
        nonconformance__capa_links__removed_at__isnull=True,
    )


def status_changed(record):
    """The writer holds the module switch and record through the status change."""
    event = Event.CAPA if isinstance(record, Capa) else Event.NC
    origins = _origins(event, record.pk, record.number).filter(
        reference__link__system_id=OuterRef("connection__system_id"),
        nonconformance__raised_by_id=OuterRef("connection__account_id"),
    )
    # Several linked records from the same system still give one notice per receiver.
    subscriptions = list(outbox.candidates(event).filter(Exists(origins)))
    if subscriptions:
        outbox.record_all(event=event, record=record, subscriptions=subscriptions)


def permitted(delivery):
    """Recheck current links under the same CAPA lock taken by link changes."""
    try:
        lock_enabled("nonconformance")
    except ModuleOff:
        return False
    if delivery.event == Event.CAPA:
        model, pk = Capa, delivery.capa_id
    elif delivery.event == Event.NC:
        model, pk = Nonconformance, delivery.nonconformance_id
    else:
        return False
    if not share_lock(model, [pk], nowait=True):
        return False
    connection = delivery.subscription.connection
    return (
        _origins(delivery.event, pk, delivery.number)
        .filter(
            reference__link__system_id=connection.system_id,
            nonconformance__raised_by_id=connection.account_id,
        )
        .exists()
    )
