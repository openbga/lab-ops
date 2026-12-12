"""Laboratory-wide settings for time worked before resolution."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Q

from accounts.acting import hold_actor
from accounts.directory import human_accounts
from accounts.models import User
from core.audit import record_event
from jobs.locks import share_lock
from region_access.scope import unrestricted_regions
from taxonomy.models import RequestCategory

from .models import TimePolicy

POLICY_LOCK = (19578, 0)


def can_manage(user):
    return (
        user is not None
        and user.is_authenticated
        and human_accounts(
            User.objects.filter(
                unrestricted_regions(user),
                pk=user.pk,
                is_active=True,
                client=None,
                groups__name="admin",
            )
        ).exists()
    )


def hold(*, writing=False):
    """Include the default, before the first setting has been saved."""
    if not connection.in_atomic_block:
        raise RuntimeError("Hold the time requirement inside a transaction.")
    lock = "pg_advisory_xact_lock" if writing else "pg_advisory_xact_lock_shared"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {lock}(%s, %s)", POLICY_LOCK)


def _stored():
    return TimePolicy.objects.prefetch_related("categories").first() or TimePolicy()


@transaction.atomic
def current(actor):
    if not can_manage(hold_actor(actor)):
        raise PermissionDenied
    hold()
    return _stored()


def required(ticket):
    """Match saved categories even after retirement, including their existing tickets."""
    return TimePolicy.objects.filter(
        Q(mode=TimePolicy.Mode.ALL)
        | Q(mode=TimePolicy.Mode.SELECTED, categories=ticket.category_id)
    ).exists()


def _selected(categories, previous):
    ids = {item.pk for item in categories}
    if not ids:
        raise ValidationError({"categories": "Choose at least one category."})
    # Hold the categories before reading their groups. A concurrent change of parent
    # or retirement must not let a new selection slip through after validation.
    share_lock(RequestCategory, ids)
    rows = RequestCategory.objects.filter(pk__in=ids)
    share_lock(RequestCategory, rows.values_list("parent_id", flat=True))
    eligible = rows.filter(
        Q(pk__in=previous) | Q(is_active=True, parent__is_active=True),
        parent__isnull=False,
    )
    if eligible.count() != len(ids):
        raise ValidationError({"categories": "Choose active categories from the list."})
    return sorted(ids)


@transaction.atomic
def update(*, actor, expected_revision, mode, categories, reason):
    actor = hold_actor(actor)
    if not can_manage(actor):
        raise PermissionDenied
    hold(writing=True)
    stored = _stored()
    if type(expected_revision) is not int or stored.revision != expected_revision:
        raise ValidationError("The time requirement changed. Reload and review it before saving.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "Explain why you are changing the time requirement."})
    if mode not in TimePolicy.Mode.values:
        raise ValidationError({"mode": "Choose when to require time worked."})
    previous = sorted(item.pk for item in stored.categories.all())
    selected = _selected(categories, previous) if mode == TimePolicy.Mode.SELECTED else []
    if mode == stored.mode and previous == selected:
        raise ValidationError("Change the time requirement before saving.")
    before = {"mode": stored.mode, "categories": previous}
    stored.mode = mode
    stored.revision += 1
    stored.save()
    stored.categories.set(selected)
    record_event(
        actor=actor,
        obj=stored,
        action="work_time.policy_changed",
        before=before,
        after={"mode": mode, "categories": selected},
        reason=reason,
    )
    return stored
