"""Staff stock counts kept apart from order quantities and ticket history."""

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, OuterRef
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from accounts.acting import acting_change
from accounts.directory import human_accounts
from accounts.models import User
from accounts.roles import ROLES
from core.audit import record_event, snapshot
from jobs.actor import is_system_account
from jobs.locks import share_lock
from locations.models import hold_locations
from region_access.clients import staff_clients
from request_forms.models import Catalog, CatalogItem
from request_forms.stock_models import SupplyStockCount
from teams.models import Team, TeamMembership

from . import services
from .selectors import staff_requests

STALE = "The stock count or its setup changed. Review the current details before saving."


def lead_memberships(actor):
    """Keep leadership and staff eligibility live in a containing query."""
    staff = human_accounts(
        User.objects.filter(
            pk=actor.pk, is_active=True, client__isnull=True, groups__name__in=ROLES
        )
    )
    return TeamMembership.objects.filter(
        Exists(staff),
        user=actor,
        is_lead=True,
        team__is_active=True,
        team__laboratory__is_active=True,
    )


def available_items(actor, *, clients=None):
    """A named catalog is available through at least one organization the lead can open."""
    if clients is None:
        clients = staff_clients(actor)
    named = Catalog.clients.through.objects.filter(catalog_id=OuterRef("catalog_id"))
    return CatalogItem.objects.filter(~Exists(named) | Exists(named.filter(client__in=clients)))


def stock_history(*, laboratory_id, item_id):
    return SupplyStockCount.objects.filter(laboratory_id=laboratory_id, item_id=item_id).order_by(
        "-pk"
    )


def stock_today(laboratory):
    return timezone.localdate(timezone=ZoneInfo(laboratory.effective_timezone))


def stock_token(team, item, latest):
    return salted_hmac(
        "desk.supply_stock",
        f"{team.pk}/{team.laboratory_id}/{team.revision}/{item.pk}/{item.revision}/"
        f"{latest.pk if latest else 0}",
        algorithm="sha256",
    ).hexdigest()


@dataclass(frozen=True)
class OrderStock:
    count: SupplyStockCount | None
    url: str


def ticket_stock_lines(*, actor, ticket, lines):
    """Return enriched lines only for an active member in this ticket's current placement.

    The caller reads all parts of the staff page in one snapshot. This service also
    checks ordinary access, so work-only and emergency readers have no stock data.
    """
    if not lines or is_system_account(actor):
        return lines
    member = (
        TeamMembership.objects.filter(
            user=actor,
            team_id=ticket.team_id,
            team__is_active=True,
            team__laboratory_id=ticket.laboratory_id,
            team__laboratory__is_active=True,
        )
        .values_list("is_lead", flat=True)
        .first()
    )
    if member is None:
        return lines
    current = services.current_staff(actor)
    if (
        not staff_requests(current)
        .filter(pk=ticket.pk, team_id=ticket.team_id, laboratory_id=ticket.laboratory_id)
        .exists()
    ):
        return lines
    ids = {line.item_id for line in lines}
    latest = (
        SupplyStockCount.objects.filter(laboratory_id=ticket.laboratory_id, item_id__in=ids)
        .order_by("item_id", "-pk")
        .distinct("item_id")
        .only("item_id", "unit", "quantity", "minimum", "counted_on")
    )
    counts = {count.item_id: count for count in latest}
    units = dict(CatalogItem.objects.filter(pk__in=ids).values_list("pk", "unit"))
    editable = (
        set(available_items(current).filter(pk__in=ids).values_list("pk", flat=True))
        if member
        else set()
    )
    result = []
    for line in lines:
        count = counts.get(line.item_id)
        if count and (count.unit != line.unit or count.unit != units.get(line.item_id)):
            count = None
        url = (
            reverse("teams:supply-stock-item", args=[ticket.team_id, line.item_id])
            if line.item_id in editable
            else ""
        )
        result.append(replace(line, stock=OrderStock(count=count, url=url)))
    return result


@acting_change
def record_count(
    *, actor, team_id, item_id, token, counted_on, quantity, minimum=None, correct=False, reason=""
):
    # acting_change holds membership rows FOR KEY SHARE against set_lead's FOR UPDATE,
    # and the account gate against removal. Hold locations and the team against configuration
    # changes, then lock catalog before item as catalog edits do. The item lock orders counts
    # from different lead teams, including the first count.
    actor = services.current_staff(actor)
    if is_system_account(actor):
        raise PermissionDenied
    hold_locations()
    member_id = lead_memberships(actor).filter(team_id=team_id).values_list("pk", flat=True).first()
    if member_id is not None:
        # A newly added membership may not have been present in the acting-account scan.
        share_lock(TeamMembership, [member_id], mode="key share")
        share_lock(Team, [team_id])
    member = lead_memberships(actor).filter(pk=member_id).select_related("team__laboratory").first()
    if member is None:
        raise PermissionDenied("Only a lead of an active team can record stock for its laboratory.")
    team = member.team
    catalog_id = (
        available_items(actor).filter(pk=item_id).values_list("catalog_id", flat=True).first()
    )
    if catalog_id is None:
        raise CatalogItem.DoesNotExist
    share_lock(Catalog, [catalog_id])
    item = CatalogItem.objects.select_for_update(no_key=True).get(pk=item_id)
    if not available_items(actor).filter(pk=item.pk).exists():
        raise CatalogItem.DoesNotExist
    history = stock_history(laboratory_id=team.laboratory_id, item_id=item.pk)
    latest = history.first()
    if (
        not isinstance(token, str)
        or not token.isascii()
        or not constant_time_compare(stock_token(team, item, latest), token)
    ):
        raise ValidationError(STALE, code="stale")
    if type(counted_on) is not date or counted_on > stock_today(team.laboratory):
        raise ValidationError({"counted_on": "Enter the day of the count, today or earlier."})
    for field, value in (("quantity", quantity), ("minimum", minimum)):
        if field == "minimum" and value is None:
            continue
        if type(value) not in (Decimal, int) or not Decimal(value).is_finite():
            raise ValidationError({field: "Enter a nonnegative decimal quantity."})
    if not isinstance(reason, str) or "\x00" in reason or len(reason) > 1000:
        raise ValidationError({"reason": "Enter a reason of at most 1000 characters."})
    reason = reason.strip()
    if correct:
        if latest is None or latest.unit != item.unit:
            raise ValidationError("Record a fresh count in the current unit.")
        if not reason:
            raise ValidationError({"reason": "Enter a reason for the correction."})
        original_id = history.filter(corrects__isnull=True).values_list("pk", flat=True).first()
        preceding = history.filter(pk__lt=original_id).values_list("counted_on", flat=True).first()
        if preceding and counted_on < preceding:
            raise ValidationError({"counted_on": "Use the preceding count’s date or a later date."})
        if (counted_on, quantity, minimum) == (latest.counted_on, latest.quantity, latest.minimum):
            raise ValidationError("Change the count date, quantity or minimum.")
    elif reason:
        raise ValidationError(
            {"reason": "Choose to correct the last count or leave the reason blank."}
        )
    elif latest and counted_on < latest.counted_on:
        raise ValidationError({"counted_on": "Use the last count's date or a later date."})
    count = SupplyStockCount(
        laboratory=team.laboratory,
        item=item,
        actor=actor,
        counted_on=counted_on,
        quantity=quantity,
        minimum=minimum,
        unit=item.unit,
        corrects=latest if correct else None,
        reason=reason,
    )
    count.full_clean()
    count.save()
    record_event(
        actor=actor,
        action="supply_stock.corrected" if correct else "supply_stock.counted",
        obj=count,
        before={"previous_count_id": latest.pk} if latest else {},
        after=snapshot(count),
        reason=reason,
    )
    return count
