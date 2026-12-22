"""Time zones for display only. Calendar calculations and form input keep their own zones."""

from datetime import datetime
from functools import cache
from zoneinfo import ZoneInfo, available_timezones

from django.conf import settings
from django.template.defaultfilters import date
from django.utils import timezone


@cache
def zone_choices():
    return [(name, name) for name in sorted(available_timezones())]


def additional_laboratories():
    """A second laboratory, even if later retired. A region alone adds no time zone."""
    from .models import INITIAL_LABORATORY_ID, PerformingLaboratory

    return PerformingLaboratory.objects.exclude(pk=INITIAL_LABORATORY_ID)


def automatic_zone(user):
    """Follow the active teams only when they agree on one effective laboratory zone."""
    zones = (
        user.team_memberships.filter(team__is_active=True, team__laboratory__is_active=True)
        .order_by()
        .values_list("team__laboratory__timezone", flat=True)
        .distinct()
    )
    names = {name or settings.TIME_ZONE for name in zones}
    return names.pop() if len(names) == 1 else settings.TIME_ZONE


def reader_zone(request, *, staff=None, multiple=None):
    """Resolve once for the page and all its components. Empty retains single-lab formatting."""
    from accounts.roles import ROLES, has_role
    from core import preferences

    user = getattr(request, "user", None)
    if not user or not user.is_authenticated or not user.pk:
        return ""
    cached = getattr(request, "_vr_reader_zone", None)
    if cached and cached[0] == user.pk:
        return cached[1]
    if multiple is None:
        multiple = additional_laboratories().exists()
    zone = ""
    if multiple:
        zone = settings.TIME_ZONE
        if staff is None:
            staff = has_role(user, *ROLES)
        if staff:
            zone = preferences.for_request(request).get(
                preferences.TIME_ZONE_KEY
            ) or automatic_zone(user)
    request._vr_reader_zone = (user.pk, zone)
    return zone


def display_time(moment, zone, fmt="Y-m-d H:i"):
    """Name the zone on visible times. Distinguish both passes of a repeated hour even
    where the abbreviation stays the same. Keep the ISO offset for machine-readable times."""
    if not moment:
        return ""
    instant = moment
    if fmt == "signed":
        # Audit facts are immutable ISO timestamps. Preserve their full precision.
        if not zone:
            return moment
        try:
            instant = datetime.fromisoformat(moment)
        except ValueError:
            return moment
        if timezone.is_naive(instant):
            return moment
    # Without a reader preference, use the active zone for both the text and ISO
    # offset. The dashboard activates the deployment zone and a watch its closing zone.
    try:
        local = timezone.localtime(instant, ZoneInfo(zone) if zone else None)
    except OverflowError:
        # A correction leaves the original instant in history. Converting it
        # can cross the year 1 or 9999 boundary in another reader's zone.
        return moment if fmt == "signed" else moment.isoformat()
    if fmt == "signed":
        return f"{local.isoformat(sep=' ')} {local.tzname()}"
    if fmt == "c":
        return local.isoformat()
    if fmt == "exact":
        fmt = "Y-m-d H:i"
    elif not zone and not fmt.endswith(" T"):
        return date(local, fmt)
    # Django leaves T blank during a repeated hour. Use the known instant's
    # zone and offset even when the deployment has only one laboratory.
    text = f"{date(local, fmt.removesuffix(' T'))} {local.tzname()}"
    if local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset():
        text += f" (UTC{local:%:z})"
    return text
