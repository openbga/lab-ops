"""Authorize a site's standing pickups and append a schedule or a reasoned stop."""

from datetime import date, time
from zoneinfo import ZoneInfo

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from accounts.acting import hold_actor
from accounts.directory import human_accounts
from accounts.models import User
from accounts.roles import ROLES
from clients.models import Client, ClientSite
from clients.permissions import require_client_manager
from core.audit import record_event
from jobs.locks import share_lock
from locations.timezones import zone_choices
from region_access.clients import countries_for, locked_client, staff_clients
from region_access.scope import unrestricted_regions
from taxonomy.models import RequestCategory

from .calendar import next_date, window
from .models import Schedule, Stop


def _staff(actor):
    return human_accounts(
        User.objects.filter(pk=actor.pk, is_active=True, client=None, groups__name__in=ROLES)
    )


def sites_for(actor, *, roles=None):
    """A ticket or a different site's country can open the directory, but not this site."""
    if actor is None:
        raise PermissionDenied
    countries = countries_for(actor)
    return ClientSite.objects.filter(
        Exists(_staff(actor)),
        unrestricted_regions(actor)
        | Q(country__in=countries)
        | Q(country="", client__country__in=countries),
        client__in=staff_clients(actor, roles=roles),
    )


def eligible_categories():
    return RequestCategory.objects.filter(
        is_active=True,
        is_restricted=False,
        is_complaint=False,
        children__isnull=True,
        parent__isnull=False,
        parent__parent__isnull=True,
        parent__is_active=True,
        parent__is_restricted=False,
        parent__is_complaint=False,
    ).exclude(Q(preset="privacy") | Q(parent__preset="privacy"))


def _hold_category(category_id):
    """Hold the category and then its current parent before directory rows, as at intake."""
    if type(category_id) is int and share_lock(RequestCategory, [category_id]):
        parent_id = RequestCategory.objects.values_list("parent_id", flat=True).get(pk=category_id)
        if (
            share_lock(RequestCategory, [parent_id])
            and eligible_categories().filter(pk=category_id).exists()
        ):
            return
    raise ValidationError({"category": "Choose an available pickup category."})


def _manager(actor):
    actor = hold_actor(actor)
    if actor is None or not _staff(actor).exists():
        raise PermissionDenied
    require_client_manager(actor)
    return actor


def _locked_site(actor, client_id, site_id):
    # Follow directory lock order. Recheck the actual country and directory scope
    # in a fresh statement after any wait for the site's row.
    try:
        locked_client(actor, client_id)
        ClientSite.objects.select_for_update().get(pk=site_id, client_id=client_id)
    except Client.DoesNotExist, ClientSite.DoesNotExist:
        raise Http404 from None
    return get_object_or_404(
        sites_for(actor).select_related("client"), pk=site_id, client_id=client_id
    )


def _reason(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 2000 or "\0" in value:
        raise ValidationError({"reason": "Give a reason of at most 2,000 characters."})
    return value.strip()


def _validate(schedule):
    days = schedule.weekdays
    if (
        not isinstance(days, (list, tuple))
        or not days
        or any(type(day) is not int or day not in range(7) for day in days)
        or len(set(days)) != len(days)
    ):
        raise ValidationError({"weekdays": "Choose one or more weekdays, each only once."})
    schedule.weekdays = sorted(days)
    for field in ("starts_at", "ends_at"):
        value = getattr(schedule, field)
        if type(value) is not time or value.tzinfo or value.second or value.microsecond:
            raise ValidationError({field: "Enter a local time in hours and minutes."})
    if schedule.ends_at <= schedule.starts_at:
        raise ValidationError({"ends_at": "End the window after it starts on the same day."})
    zone = schedule.time_zone
    if not isinstance(zone, str) or zone not in dict(zone_choices()):
        raise ValidationError({"time_zone": "Choose a time zone."})
    now = timezone.now()
    if (
        type(schedule.first_on) is not date
        or schedule.first_on < now.astimezone(ZoneInfo(zone)).date()
    ):
        raise ValidationError({"first_on": "Choose today or later in the pickup time zone."})
    if schedule.last_on is not None and (
        type(schedule.last_on) is not date or schedule.last_on < schedule.first_on
    ):
        raise ValidationError({"last_on": "Choose the first date or a later date."})
    first = next_date(schedule)
    if first is None:
        raise ValidationError({"weekdays": "Choose a weekday within the selected dates."})
    try:
        _, end = window(schedule, first)
    except OverflowError:
        raise ValidationError({"first_on": "Choose an earlier first date."}) from None
    if end <= now:
        raise ValidationError(
            {"first_on": "The first pickup window has ended. Choose a later date."}
        )


def _check_duplicates(schedule):
    """With the site locked, look for a common service day in the same window."""
    candidates = Schedule.objects.filter(
        Q(last_on=None) | Q(last_on__gte=schedule.first_on),
        site=schedule.site,
        stop__isnull=True,
        category_id=schedule.category_id,
        weekdays__overlap=schedule.weekdays,
        starts_at=schedule.starts_at,
        ends_at=schedule.ends_at,
        time_zone=schedule.time_zone,
        first_on__lte=schedule.last_on or date.max,
    ).only("weekdays", "first_on", "last_on")
    for other in candidates:
        common = Schedule(
            first_on=max(schedule.first_on, other.first_on),
            last_on=min(schedule.last_on or date.max, other.last_on or date.max),
            weekdays=sorted(set(schedule.weekdays).intersection(other.weekdays)),
        )
        if next_date(common) is not None:
            raise ValidationError(
                "Another standing pickup already covers this category and window."
            )


@transaction.atomic
def create_schedule(
    *,
    actor,
    client_id,
    site_id,
    category_id,
    weekdays,
    first_on,
    last_on,
    starts_at,
    ends_at,
    time_zone,
    reason,
):
    actor = _manager(actor)
    if not sites_for(actor).filter(client_id=client_id, pk=site_id).exists():
        raise Http404
    _hold_category(category_id)
    site = _locked_site(actor, client_id, site_id)
    if not site.is_active or not site.client.is_active:
        raise ValidationError("Choose an active site of an active organization.")
    schedule = Schedule(
        actor=actor,
        site=site,
        category_id=category_id,
        weekdays=weekdays,
        first_on=first_on,
        last_on=last_on,
        starts_at=starts_at,
        ends_at=ends_at,
        time_zone=time_zone,
        reason=_reason(reason),
    )
    _validate(schedule)
    _check_duplicates(schedule)
    schedule.save(force_insert=True)
    record_event(actor=actor, action="pickups.created", obj=schedule)
    return schedule


@transaction.atomic
def stop_schedule(*, actor, client_id, site_id, schedule_id, reason):
    actor = _manager(actor)
    # The worker takes this same lock before checking for a stop or opening a ticket.
    schedule = get_object_or_404(
        Schedule.objects.select_for_update(),
        pk=schedule_id,
        site_id=site_id,
        site__in=sites_for(actor).filter(client_id=client_id),
    )
    _locked_site(actor, client_id, site_id)
    if Stop.objects.filter(schedule=schedule).exists():
        raise ValidationError("This standing pickup has already stopped.")
    stop = Stop.objects.create(actor=actor, schedule=schedule, reason=_reason(reason))
    record_event(actor=actor, action="pickups.stopped", obj=schedule, after={"stop": stop.pk})
    return stop
