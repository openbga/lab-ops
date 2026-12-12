"""Scoped ticket references. All endpoints run under the connection gate in transport."""

import json

from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db.models import Exists, OuterRef
from django.http import Http404
from django.urls import path

from clients.models import Client, ClientSite
from desk.models import ServiceRequest
from links.identifiers import clean_identifier
from links.masking import is_person_type
from links.models import ExternalSystem, LinkAttachment, LinkRole, RecordType
from links.services import _receive_ticket_link
from taxonomy.models import RequestCategory

from . import snapshots
from .models import Scope
from .services import tickets
from .transport import Problem, Result, endpoint, fields, string

LIMIT = 50
REFERENCE = ("record_type", "identifier")


def _reference(data):
    record_type = string(data, "record_type", 20)
    if record_type not in RecordType.values:
        raise Problem(400)
    return {
        "record_type": record_type,
        "identifier": clean_identifier(string(data, "identifier", 200)),
        "identifier_scheme": string(data, "identifier_scheme", 40, required=False),
    }


def read_reference(data):
    reference = _reference(data)
    if is_person_type(reference["record_type"]):
        raise Problem(400)
    return reference


def referenced_tickets(scope, system, reference):
    # One ticket may carry this exact key in several roles. A removed reference must
    # never qualify a ticket, even if a different attachment is current.
    attached = LinkAttachment.objects.filter(
        request_id=OuterRef("pk"),
        removed_at__isnull=True,
        is_person=False,
        link__system=system,
        link__is_person=False,
        **{f"link__{key}": value for key, value in reference.items()},
    )
    return scope.filter(Exists(attached))


def locked_tickets(scope):
    """For an already bounded queryset, keep the caller's ordering and related reads.

    As in desk.selectors.locked_in_scope, first identify eligible tickets. Lock those rows
    by PK alone, then the independent rows governing access. A fresh statement checks
    the entire predicate again after any waits. The connection gate holds the grants.
    """
    ids = list(scope.values_list("pk", flat=True))
    rows = list(
        ServiceRequest.objects.filter(pk__in=ids)
        .order_by("pk")
        .select_for_update(of=("self",))
        .values_list("category_id", "client_id", "site_id")
    )
    for index, model in enumerate((RequestCategory, Client, ClientSite)):
        list(
            model.objects.filter(pk__in={row[index] for row in rows})
            .order_by("pk")
            .select_for_update(no_key=True)
            .values_list("pk", flat=True)
        )
    return list(scope.filter(pk__in=ids))


def _item(connection, data):
    fields(
        data,
        required=("ticket", *REFERENCE),
        optional=("identifier_scheme", "display_label", "url", "role", "snapshot"),
    )
    ticket = string(data, "ticket", 20)
    reference = _reference(data)
    if is_person_type(reference["record_type"]):
        if not connection.allow_person_links:
            raise PermissionDenied
        fields(data, required=("ticket", *REFERENCE))
    role = string(data, "role", 20, required=False)
    if "role" in data and role not in LinkRole.values:
        raise Problem(400)
    values = None
    if "snapshot" in data:
        values = fields(data["snapshot"], optional=connection.snapshot_keys)
        values = {key: string(values, key, 200) for key in values}
    return ticket, {
        **reference,
        "display_label": string(data, "display_label", 120, required=False),
        "url": string(data, "url", 500, required=False),
        "role": role,
        "snapshot": values,
    }


def _write(call, items):
    call.require(Scope.LINKS)
    if not isinstance(items, list) or not 1 <= len(items) <= LIMIT:
        raise Problem(400)
    parsed = [_item(call.connection, item) for item in items]
    keys = {
        (number, item["record_type"], item["identifier_scheme"], item["identifier"])
        for number, item in parsed
    }
    if len(keys) != len(items):
        raise Problem(400)
    numbers = {number for number, _ in parsed}
    scope = tickets(call.connection).filter(number__in=numbers)
    targets = {row.number: row for row in locked_tickets(scope)}
    if targets.keys() != numbers:
        raise Http404
    if call.replay:
        call.require(Scope.LINKS)
        return None
    system = ExternalSystem.objects.select_for_update().get(pk=call.system.pk)
    for number, item in parsed:
        attachment = _receive_ticket_link(call, system=system, request=targets[number], **item)
        if item["snapshot"] is not None:
            snapshots.replace(attachment, call.connection, item["snapshot"])
    return Result({"accepted": len(items)}, ticket_ids=[row.pk for row in targets.values()])


@endpoint("links.write", Scope.LINKS, method="POST", mutation=True)
def write(call, data):
    return _write(call, [data])


@endpoint("links.batch", Scope.LINKS, method="POST", mutation=True)
def batch(call, data):
    fields(data, required=("links",))
    return _write(call, data["links"])


@endpoint("links.find", Scope.LINKS, method="POST")
def find(call, data):
    call.require(Scope.LINKS)
    fields(data, required=REFERENCE, optional=("identifier_scheme", "cursor"))
    reference = read_reference(data)
    scope = referenced_tickets(tickets(call.connection), call.system, reference)
    # Bind the signed position to the system and typed key, keeping the key out of the cursor.
    signer = signing.Signer(salt=json.dumps(["inbound.links", call.system.pk, reference]))
    if "cursor" in data:
        try:
            after = int(signer.unsign(string(data, "cursor", 512)))
        except (ValueError, signing.BadSignature) as error:
            raise Problem(400) from error
        scope = scope.filter(pk__gt=after)
    scope = scope.order_by("pk")
    ids = list(scope.values_list("pk", flat=True)[: LIMIT + 1])
    rows = locked_tickets(scope.filter(pk__in=ids))
    call.require(Scope.LINKS)
    cursor = signer.sign(str(rows[LIMIT - 1].pk)) if len(rows) > LIMIT else None
    rows = rows[:LIMIT]
    return Result(
        {
            "tickets": [{"number": row.number} for row in rows],
            "next_cursor": cursor,
        },
        ticket_ids=[row.pk for row in rows],
    )


urlpatterns = [
    path("ticket-links/", write, name="ticket-link"),
    path("ticket-links/batch/", batch, name="ticket-link-batch"),
    path("ticket-links/find/", find, name="ticket-link-find"),
]
