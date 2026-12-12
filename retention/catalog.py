"""Register only records with a permission-aware query and a stable, non-personal reference."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import cache

from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import models
from django.db.models.functions import TruncDate
from django.http import Http404
from django.utils import timezone

from core import modules

CATEGORIES = {
    "tickets": "Tickets",
    "files": "Files",
    "quality": "Quality records",
    "privacy": "Privacy records",
    "audit": "Audit and access records",
}


def day(field):
    """Retention periods follow laboratory dates, regardless of a reader's display zone."""
    return TruncDate(field, tzinfo=timezone.get_default_timezone())


@dataclass(frozen=True)
class Source:
    key: str
    category: str
    label: str
    anchor: str
    records: Callable[..., models.QuerySet]
    reference: Callable[..., str]
    href: Callable[..., str | None] | None = None
    module: str = ""
    allowed: Callable[..., bool] | None = None
    number_field: str = ""
    lock: Callable | None = None


@cache
def catalog():
    from .sources import files, private, quality

    sources = {}
    for source in (*files.SOURCES, *quality.SOURCES, *private.SOURCES):
        if source.category not in CATEGORIES or source.key in sources:
            raise ImproperlyConfigured("Unknown class or repeated retention record type.")
        sources[source.key] = source
    return sources


def _visible(actor, source):
    return (not source.module or modules.is_enabled(source.module)) and (
        source.allowed is None or source.allowed(actor)
    )


def sources_for(actor, category):
    return authorized_sources(actor, category)[1]


def authorized_sources(actor, category):
    from .services import require_admin

    actor = require_admin(actor)
    if category not in CATEGORIES:
        raise Http404
    return actor, [
        source
        for source in catalog().values()
        if source.category == category and _visible(actor, source)
    ]


def primary_key(model, value):
    """Parse a canonical key before using it in PostgreSQL or a hold's identity."""
    try:
        key = model._meta.pk.to_python(value)
    except ValueError, ValidationError, TypeError, OverflowError:
        raise Http404 from None
    if key is None or str(key) != str(value):
        raise Http404
    return key


def target(actor, source, record_id, *, lock=False):
    """Read from the original authorized queryset even for a bookmarked hold form."""
    from .services import require_admin

    actor = require_admin(actor)
    kind = catalog().get(source)
    if kind is None:
        raise Http404
    if lock and kind.module:
        modules.lock_enabled(kind.module)
    if not _visible(actor, kind):
        raise Http404
    records = kind.records(actor)
    model = records.model
    key = primary_key(model, record_id)
    try:
        record = records.get(pk=key)
        if lock:
            # Lock the stable subject, not the selector's joins or a historical revision.
            # Some subjects also need the parent's access lock first.
            if kind.lock:
                kind.lock(actor, record)
            model._base_manager.select_for_update().only("pk").get(pk=key)
            if not _visible(actor, kind):
                raise Http404
            record = kind.records(actor).get(pk=key)
    except model.DoesNotExist:
        raise Http404 from None
    return kind, record
