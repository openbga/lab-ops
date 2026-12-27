"""The internal stock register. The lot row serializes movements, including recounts."""

from datetime import date, timedelta
from decimal import Decimal, localcontext

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, Exists, F, Min, OuterRef, Q, Sum, When
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.acting import acting_change
from accounts.directory import human_accounts
from accounts.models import User
from accounts.roles import ROLES
from core.audit import record_event
from core.models import LabModule
from core.modules import lock_enabled, require_enabled
from locations.models import PerformingLaboratory, hold_locations
from region_access.scope import unrestricted_regions

from .models import DIGITS, MAXIMUM, Item, ItemEdit, Lot, Movement, MovementKind

MODULE = "inventory"
MANAGERS = ("admin", "supervisor")
EXPIRY_DAYS = 30


def today():
    return timezone.localdate(timezone=timezone.get_default_timezone())


def readers(user, roles=ROLES):
    """A live access check for lists, records and Audit review."""
    if not isinstance(user, User) or user.pk is None:
        return User.objects.none()
    return human_accounts(
        User.objects.filter(
            Exists(LabModule.objects.filter(key=MODULE, is_enabled=True)),
            unrestricted_regions(user),
            pk=user.pk,
            is_active=True,
            client=None,
            groups__name__in=roles,
        )
    )


def can_read(user):
    return readers(user).exists()


def can_manage(user):
    return readers(user, MANAGERS).exists()


def _visible(user, model):
    require_enabled(MODULE)
    allowed = readers(user)
    if not allowed.exists():
        raise PermissionDenied
    # A queryset created before an access change must still use current scope.
    return model.objects.filter(Exists(allowed))


def visible_items(user):
    return _visible(user, Item).select_related("laboratory")


def visible_item_edits(user):
    return _visible(user, ItemEdit).select_related("actor")


def visible_lots(user, *, day=None):
    # Keep usable stock on the first page even after many old lots accumulate.
    priority = Case(When(balance=0, then=2), When(expires_on__lt=day or today(), then=1), default=0)
    return (
        _visible(user, Lot)
        .select_related("item__laboratory")
        .alias(priority=priority)
        .order_by("priority", "expires_on", "number", "pk")
    )


def visible_movements(user):
    return _visible(user, Movement).select_related("lot__item__laboratory", "actor")


def annotated_items(user, *, day=None):
    """Available through the end of the expiry date. Empty lots need no attention."""
    day = day or today()
    available = Q(lots__expires_on__isnull=True) | Q(lots__expires_on__gte=day)
    stocked = Lot.objects.filter(item_id=OuterRef("pk"), balance__gt=0)
    return visible_items(user).annotate(
        available=Sum("lots__balance", filter=available, default=Decimal(0)),
        next_expiry=Min(
            "lots__expires_on", filter=Q(lots__balance__gt=0, lots__expires_on__gte=day)
        ),
        has_expired=Exists(stocked.filter(expires_on__lt=day)),
        expiring=Exists(stocked.filter(expires_on__range=(day, day + timedelta(days=EXPIRY_DAYS)))),
        low=Q(minimum__isnull=False, available__lte=F("minimum")),
    )


def _manager(actor):
    manager = readers(actor, MANAGERS).first()
    if manager is None:
        raise PermissionDenied
    return manager


def _begin(actor):
    lock_enabled(MODULE)
    hold_locations()
    return _manager(actor)


def _text(model, field, value):
    if not isinstance(value, str) or "\x00" in value:
        raise ValidationError({field: _("Enter valid text.")})
    value = value.strip()
    if field != "reason":
        if len(value.splitlines()) > 1:
            raise ValidationError({field: _("Enter a single line.")})
        # Identifiers and edits must be distinct after the browser collapses whitespace.
        value = " ".join(value.split())
    try:
        return model._meta.get_field(field).clean(value, None)
    except ValidationError as error:
        raise ValidationError({field: error}) from error


def _quantity(value, *, field="quantity", allow_zero=False):
    if type(value) not in (int, Decimal) or not Decimal(value).is_finite():
        raise ValidationError({field: _("Enter an exact decimal number.")})
    try:
        amount = Lot._meta.get_field("balance").clean(value, None)
    except ValidationError as error:
        raise ValidationError({field: error}) from error
    if not allow_zero and amount == 0:
        raise ValidationError({field: _("Enter a quantity greater than zero.")})
    return amount or Decimal(0)


def _minimum(value):
    return None if value is None else _quantity(value, field="minimum", allow_zero=True)


def _expiry(value):
    if value is not None and type(value) is not date:
        raise ValidationError({"expires_on": _("Enter a valid date.")})
    return value


def _edit_reason(value):
    reason = _text(Movement, "reason", value)
    if not reason:
        raise ValidationError({"reason": _("Enter a reason for the change.")})
    return reason


def _insert(row, constraint, field, message):
    try:
        with transaction.atomic():
            row.save(force_insert=True)
    except IntegrityError as error:
        if error.__cause__.diag.constraint_name == constraint:
            raise ValidationError({field: message}) from error
        raise


@acting_change
def create_item(*, actor, laboratory, code, name, unit, minimum=None):
    actor = _begin(actor)
    if (
        not isinstance(laboratory, PerformingLaboratory)
        or not PerformingLaboratory.objects.filter(pk=laboratory.pk, is_active=True).exists()
    ):
        raise ValidationError({"laboratory": _("Choose an active performing laboratory.")})
    item = Item(
        laboratory=laboratory,
        code=_text(Item, "code", code),
        name=_text(Item, "name", name),
        unit=_text(Item, "unit", unit),
        minimum=_minimum(minimum),
        created_by=actor,
    )
    _insert(item, "inventory_item_code", "code", _("This laboratory already uses this item code."))
    record_event(
        actor=actor,
        obj=item,
        action="inventory.item_created",
        after={"laboratory": item.laboratory_id, "revision": item.revision},
    )
    return item


@acting_change
def edit_item(*, actor, item_id, revision, name, minimum, reason):
    _begin(actor)
    item = get_object_or_404(
        Item.objects.select_related("laboratory").select_for_update(of=("self",)),
        pk=item_id,
    )
    actor = _manager(actor)
    _active(item)
    if type(revision) is not int or revision != item.revision:
        raise ValidationError(
            _("This item changed. Reload it and check the current details."), code="stale"
        )
    reason = _edit_reason(reason)
    name = _text(Item, "name", name)
    minimum = _minimum(minimum)
    if (name, minimum) == (item.name, item.minimum):
        raise ValidationError(_("Change at least one detail before saving."))
    previous_name, previous_minimum = item.name, item.minimum
    item.name, item.minimum = name, minimum
    item.revision += 1
    item.save(update_fields=["name", "minimum", "revision"])
    edit = ItemEdit.objects.create(
        item=item,
        revision=item.revision,
        previous_name=previous_name,
        previous_minimum=previous_minimum,
        name=name,
        minimum=minimum,
        actor=actor,
        reason=reason,
    )
    record_event(
        actor=actor,
        obj=item,
        action="inventory.item_edited",
        before={"revision": revision},
        after={"revision": item.revision, "edit": edit.pk},
        reason=reason,
    )
    return item


def _record(actor, lot, kind, delta, reason="", **details):
    movement = Movement.objects.create(
        lot=lot,
        revision=lot.revision,
        kind=kind,
        delta=delta,
        balance=lot.balance,
        reason=reason,
        actor=actor,
        **details,
    )
    record_event(
        actor=actor,
        obj=lot,
        action=f"inventory.{kind}",
        before={"revision": lot.revision - 1} if lot.revision > 1 else {},
        after={"revision": lot.revision, "movement": movement.pk, "item": lot.item_id},
        reason=reason,
    )
    return lot


def _active(item):
    if not item.laboratory.is_active:
        raise ValidationError(_("This performing laboratory is inactive."))


@acting_change
def receive_lot(*, actor, item_id, number, location, quantity, expires_on=None):
    actor = _begin(actor)
    item = get_object_or_404(Item.objects.select_related("laboratory"), pk=item_id)
    _active(item)
    lot = Lot(
        item=item,
        number=_text(Lot, "number", number),
        location=_text(Lot, "location", location),
        expires_on=_expiry(expires_on),
        balance=_quantity(quantity),
    )
    _insert(
        lot, "inventory_lot_number", "number", _("This item already has a lot with this number.")
    )
    return _record(actor, lot, MovementKind.RECEIPT, lot.balance)


def _locked_lot(actor, lot_id, revision):
    _begin(actor)
    lot = get_object_or_404(
        Lot.objects.select_related("item__laboratory").select_for_update(of=("self",)),
        pk=lot_id,
    )
    actor = _manager(actor)
    _active(lot.item)
    if type(revision) is not int or revision != lot.revision:
        raise ValidationError(
            _("This lot changed. Reload it and check the current balance."), code="stale"
        )
    return actor, lot


@acting_change
def edit_lot(*, actor, lot_id, revision, location, expires_on, reason):
    actor, lot = _locked_lot(actor, lot_id, revision)
    reason = _edit_reason(reason)
    location = _text(Lot, "location", location)
    expires_on = _expiry(expires_on)
    if (location, expires_on) == (lot.location, lot.expires_on):
        raise ValidationError(_("Change at least one detail before saving."))
    previous_location, previous_expires_on = lot.location, lot.expires_on
    lot.location, lot.expires_on = location, expires_on
    lot.revision += 1
    lot.save(update_fields=["location", "expires_on", "revision"])
    return _record(
        actor,
        lot,
        MovementKind.EDIT,
        Decimal(0),
        reason,
        previous_location=previous_location,
        previous_expires_on=previous_expires_on,
        location=location,
        expires_on=expires_on,
    )


def _move(actor, lot_id, revision, quantity, reason, kind):
    actor, lot = _locked_lot(actor, lot_id, revision)
    reason = _text(Movement, "reason", reason)
    amount = _quantity(quantity, allow_zero=kind == MovementKind.RECOUNT)
    with localcontext() as context:
        # One extra digit so a receipt that crosses the field limit is refused exactly.
        context.prec = DIGITS + 1
        if kind == MovementKind.RECOUNT:
            if not reason:
                raise ValidationError({"reason": _("Enter a reason for the recount.")})
            delta = amount - lot.balance
        elif kind == MovementKind.ISSUE:
            if lot.expires_on is not None and lot.expires_on < today():
                raise ValidationError(_("This lot has expired."))
            if amount > lot.balance:
                raise ValidationError({"quantity": _("This exceeds the lot balance.")})
            delta = -amount
        else:
            delta = amount
        lot.balance += delta
    if lot.balance > MAXIMUM:
        raise ValidationError({"quantity": _("This receipt would exceed the maximum lot balance.")})
    lot.revision += 1
    lot.save(update_fields=["balance", "revision"])
    return _record(actor, lot, kind, delta, reason)


@acting_change
def receive_stock(*, actor, lot_id, revision, quantity, reason=""):
    return _move(actor, lot_id, revision, quantity, reason, MovementKind.RECEIPT)


@acting_change
def issue_stock(*, actor, lot_id, revision, quantity, reason=""):
    return _move(actor, lot_id, revision, quantity, reason, MovementKind.ISSUE)


@acting_change
def recount_stock(*, actor, lot_id, revision, quantity, reason):
    return _move(actor, lot_id, revision, quantity, reason, MovementKind.RECOUNT)
