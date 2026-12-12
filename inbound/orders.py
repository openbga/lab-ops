"""Read the scoped supply-order and pickup ticket projection."""

import re
from collections import defaultdict
from datetime import UTC, datetime

from django.core import signing
from django.db.models import F, Q
from django.urls import path

from clients.models import Client
from request_forms.kinds import MAX_ITEM_QUANTITY, TEXT_LIMITS
from request_forms.models import CLIENT_SEES, Audience, CatalogItem, FieldKind, FieldValue
from request_forms.protection import read as read_answer

from . import services
from .models import Scope
from .tickets import locked_tickets, read_reference, referenced_tickets
from .transport import Problem, Result, endpoint, fields, string

CURSOR_SALT = "inbound.orders.v1"
DEFAULT_LIMIT = 25
MAX_LIMIT = 50
TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
NUMBER = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
TEMPORAL_FIELDS = {
    FieldKind.DATE: re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}"),
    FieldKind.DATETIME: re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}"),
    FieldKind.TIME: re.compile(r"[0-9]{2}:[0-9]{2}"),
}


def _timestamp(value):
    if not TIMESTAMP.fullmatch(value):
        raise ValueError
    return datetime.fromisoformat(value).astimezone(UTC)


def _iso(value):
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _scoped_orders(call, data):
    code = string(data, "account_code", 40)
    if data["account_code"] != code:
        raise Problem(404, "not_found")
    account = call.connection.clients.only("pk", "account_number").get(
        account_number=code, is_active=True
    )
    scope = (
        services.tickets(call.connection, orders=True)
        .filter(client_id=account.pk, client__account_number=code)
        .exclude(number="")
        .select_related("site")
        .only(
            "number", "status", "updated_at", "site__code", "site__name", "client_id", "category_id"
        )
    )
    return account, scope


def _check_account(account):
    # Lock after the selected tickets so the order follows other ticket operations. Even an
    # empty page needs the account to be current before the API confirms that it is in scope.
    Client.objects.select_for_update(no_key=True).only("pk").get(
        pk=account.pk, account_number=account.account_number, is_active=True
    )


def _after(updated_at, pk):
    return Q(updated_at__gt=updated_at) | Q(updated_at=updated_at, pk__gt=pk)


def _boundary(context, data):
    if "cursor" not in data:
        return None
    encoded = string(data, "cursor", 512)
    try:
        claimed, timestamp, pk = signing.loads(encoded, salt=CURSOR_SALT)
        if claimed != context:
            raise ValueError
        return _timestamp(timestamp), pk
    except signing.BadSignature, ValueError, OverflowError, TypeError:
        raise Problem(400, "invalid_cursor") from None


def _list_query(data):
    try:
        since = _timestamp(string(data, "changed_since", 33))
    except ValueError, OverflowError:
        raise Problem(400, "invalid_request") from None
    if "limit" not in data:
        return since, DEFAULT_LIMIT
    limit = string(data, "limit", 2)
    if not re.fullmatch(r"[1-9][0-9]?", limit) or int(limit) > MAX_LIMIT:
        raise Problem(400, "invalid_request")
    return since, int(limit)


def _answer(kind, value):
    # Preserve the captured decimal text and local wall time. Accept only their stored shapes.
    if kind in TEMPORAL_FIELDS:
        return value if isinstance(value, str) and TEMPORAL_FIELDS[kind].fullmatch(value) else None
    if kind == FieldKind.NUMBER:
        return value if isinstance(value, str) and NUMBER.fullmatch(value) else None
    if kind in TEXT_LIMITS or kind == FieldKind.CHOICE:
        return (
            value if isinstance(value, str) and len(value) <= TEXT_LIMITS.get(kind, 120) else None
        )
    if kind == FieldKind.MULTIPLE_CHOICE:
        if isinstance(value, list) and all(
            isinstance(choice, str) and len(choice) <= 120 for choice in value
        ):
            return value
    if kind in (FieldKind.YES_NO, FieldKind.CONFIRMATION) and isinstance(value, bool):
        return value
    return None


def _item_lines(value):
    if not isinstance(value, list):
        return
    for item in value:
        if not isinstance(item, dict):
            continue
        item_id, code, quantity = item.get("item"), item.get("code"), item.get("quantity")
        if type(quantity) is not int or not 1 <= quantity <= MAX_ITEM_QUANTITY:
            continue
        if code is not None and (not isinstance(code, str) or len(code) > 40):
            continue
        # Older captures can lack a code or have lost the catalog row. Preserve their quantities.
        catalog_item = item_id if type(item_id) is int and 0 < item_id < 2**63 else None
        yield catalog_item, {"code": code or None, "quantity": quantity}


def _project(call, account, tickets):
    if not tickets:
        return []
    answers = defaultdict(dict)
    items = defaultdict(list)
    allowed = call.connection.order_fields.filter(pk__in=services.order_fields())
    # One statement checks the live definition and captured classification together before
    # fetching any answer. Only stable, explicitly granted fields on the ticket's own form match.
    captured = (
        FieldValue.objects.filter(
            Q(audience__in=CLIENT_SEES)
            | Q(
                filled_form__template_key="pickup",
                key="courier",
                kind=FieldKind.SHORT_TEXT,
                audience=Audience.STAFF,
            ),
            filled_form__request_id__in=[ticket.pk for ticket in tickets],
            filled_form__template_key=F("filled_form__template__key"),
            field__in=allowed,
            field__template_id=F("filled_form__template_id"),
            field__template__category_id=F("filled_form__request__category_id"),
            key=F("field__key"),
            kind=F("field__kind"),
            superseded_at__isnull=True,
            holds_patient_information=False,
            value__isnull=False,
        )
        .order_by("filled_form_id", "position", "pk")
        .values_list("filled_form__request_id", "key", "kind", "value")
    )
    for ticket_id, key, kind, stored in captured:
        value = read_answer(stored)
        if kind == FieldKind.ITEMS:
            items[ticket_id].extend(_item_lines(value))
            continue
        answer = _answer(kind, value)
        if answer is not None:
            answers[ticket_id][key] = answer

    item_ids = {item_id for lines in items.values() for item_id, _ in lines if item_id is not None}
    catalogs = dict(CatalogItem.objects.filter(pk__in=item_ids).values_list("pk", "catalog__key"))
    return [
        {
            "number": ticket.number,
            "status": ticket.status,
            "account_code": account.account_number,
            "site": {"code": ticket.site.code, "name": ticket.site.name},
            "updated_at": _iso(ticket.updated_at),
            "items": [
                {"catalog_key": catalogs.get(item_id), **line} for item_id, line in items[ticket.pk]
            ],
            "fields": answers[ticket.pk],
        }
        for ticket in tickets
    ]


@endpoint("orders.list", Scope.ORDERS)
def list_orders(call, data):
    fields(data, required=("account_code", "changed_since"), optional=("limit", "cursor"))
    since, limit = _list_query(data)
    account, scope = _scoped_orders(call, data)
    context = [call.connection.pk, account.pk, _iso(since)]
    prior = _boundary(context, data)
    scope = scope.filter(updated_at__gte=since).order_by("updated_at", "pk")
    if prior is not None:
        scope = scope.filter(_after(*prior))

    # Use the bounds from the first reading, even if a ticket changes while we wait for locks.
    # Otherwise a moved ticket could jump the cursor over rows outside the selected page.
    window = list(scope.values_list("updated_at", "pk")[:limit])
    orders, next_cursor = [], None
    if window:
        end_at, end_pk = window[-1]
        beyond = _after(end_at, end_pk)
        orders = locked_tickets(scope.filter(pk__in=[pk for _, pk in window]).exclude(beyond))
        if scope.filter(beyond).exists():
            next_cursor = signing.dumps([context, _iso(end_at), end_pk], salt=CURSOR_SALT)
    _check_account(account)
    return Result(
        {"orders": _project(call, account, orders), "next_cursor": next_cursor},
        ticket_ids=[ticket.pk for ticket in orders],
    )


def _one(call, account, scope, *, reference=False):
    candidate_ids = list(scope.order_by("pk").values_list("pk", flat=True)[:2])
    orders = locked_tickets(scope.filter(pk__in=candidate_ids))
    _check_account(account)
    if reference:
        # Check again after waiting, including new matches beyond the originally locked rows.
        found = list(scope.order_by("pk").values_list("pk", flat=True)[:2])
        if len(found) > 1:
            raise Problem(409, "ambiguous_reference")
        if found != [order.pk for order in orders]:
            raise Problem(404, "not_found")
    if len(orders) != 1:
        raise Problem(404, "not_found")
    return Result(_project(call, account, orders)[0], ticket_ids=[orders[0].pk])


@endpoint("orders.read", Scope.ORDERS)
def read_order(call, data, number):
    fields(data, required=("account_code",))
    if not re.fullmatch(r"REQ-[0-9]{1,16}", number):
        raise Problem(404, "not_found")
    account, scope = _scoped_orders(call, data)
    return _one(call, account, scope.filter(number=number))


@endpoint("orders.reference", Scope.ORDERS, method="POST")
def read_order_reference(call, data):
    fields(
        data,
        required=("account_code", "record_type", "identifier"),
        optional=("identifier_scheme",),
    )
    reference = read_reference(data)
    account, scope = _scoped_orders(call, data)
    return _one(call, account, referenced_tickets(scope, call.system, reference), reference=True)


urlpatterns = [
    path("orders/", list_orders, name="order-list"),
    path("orders/by-reference/", read_order_reference, name="order-reference"),
    path("orders/<str:number>/", read_order, name="order-detail"),
]
