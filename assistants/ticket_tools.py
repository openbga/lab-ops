"""Directory, desk and portal tools use their ordinary page scopes.

A ticket that needs emergency access, even one currently open on screen, has no
assistant representation. Both the historical and live form definitions apply.
"""

from datetime import date
from functools import partial

from django.core.exceptions import ValidationError
from django.db.models import Q, Value
from django.db.models.functions import Concat, Trim

from clients.portal import current_access
from desk.date_filters import between_dates
from desk.models import Channel, EntryKind, Status
from desk.portal_scope import portal_requests
from desk.selectors import staff_requests
from desk.visibility import client_visible
from links.identifiers import url_on_system_host
from region_access.clients import staff_clients
from request_forms import kinds
from request_forms.models import CLIENT_SEES, FieldValue
from request_forms.selectors import portal_menu
from service_levels.selectors import CLOCK_STATES, annotate_clock_state
from taxonomy.choices import Priority

from . import desk_actions, portal_intake, staff_intake
from .models import DeskAction, Disclosure, Group
from .schema import Context, Field, Result, Tool, Unavailable, offsets, page, rows


def staff_tickets(user):
    """Also the scope for the separately authorized single-value lookup."""
    return staff_requests(user).filter(category__is_restricted=False)


def _require_portal(user):
    # The browser retains self-raised tickets even when access has ended.
    if current_access(user) is None:
        raise Unavailable()


def _tickets(context: Context, portal: bool, *, detail=False):
    fields = ["number", "status", "created_at", "updated_at", "site__name", "category__name"]
    if detail:
        fields.append("revision")
    if Disclosure.TEXT in context.classes:
        fields.append("subject")
        if detail:
            fields.append("client_reference")
            if not portal:
                fields.append("resolution_summary")
    if portal:
        _require_portal(context.user)
        return (
            portal_requests(context.user)
            .filter(category__is_restricted=False)
            .select_related("site", "category")
            .only(*fields, "category__client_label")
        )
    records = staff_tickets(context.user).select_related("site", "category", "team", "client")
    fields.extend(
        [
            "priority",
            "team__name",
            "client__name",
            "client__account_number",
            "is_complaint",
        ]
    )
    if detail and Disclosure.CONTACTS in context.classes:
        records = records.select_related("contact")
        fields.extend(["contact__name", "contact__phone", "contact__email", "reported_by"])
    return annotate_clock_state(records.only(*fields)).annotate(assigned=Q(assignee__isnull=False))


def _related(data, args, name, query, render):
    rows, following = page(query, args.get(f"{name}_offset", 0), 50)
    data[name] = [render(row) for row in rows]
    if following is not None:
        data[f"{name}_next_offset"] = following


def _ticket_row(context, ticket, portal):
    data = {
        "url": (
            context.url("portal:request-detail", ticket.number)
            if portal
            else context.url("desk:request-detail", ticket.pk)
        ),
        "number": ticket.number,
        "status": ticket.status,
        "category": ticket.category.portal_label if portal else ticket.category.name,
        "created_at": ticket.created_at.isoformat(),
        "updated_at": ticket.updated_at.isoformat(),
    }
    if ticket.site_id:
        data["site"] = ticket.site.name
    if Disclosure.TEXT in context.classes:
        data["subject"] = ticket.subject
    if portal:
        data["status_label"] = ticket.client_status_label
        return data
    data.update(
        team=ticket.team.name,
        priority=ticket.priority,
        clock=ticket.clock_state,
        is_complaint=ticket.is_complaint,
        assigned=ticket.assigned,
    )
    if ticket.clock_due_at:
        data["clock_due_at"] = ticket.clock_due_at.isoformat()
    if ticket.client_id:
        data.update(client=ticket.client.name, account_code=ticket.client.account_number)
    return data


def _date_filter(args, name):
    def day(suffix):
        value = args.get(f"{name}_{suffix}")
        if value is None:
            return None
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValidationError("Invalid date.") from exc

    start, end = day("from"), day("to")
    if start and end and start > end:
        raise ValidationError("The date range is reversed.")
    return between_dates(f"{name}_at", start, end)


def _search_tickets(context: Context, args: dict, *, portal: bool) -> Result:
    records = _tickets(context, portal).filter(
        _date_filter(args, "created"), _date_filter(args, "updated")
    )
    if "number" in args:
        records = records.filter(number=args["number"].upper())
    if "status" in args:
        records = records.filter(status=args["status"])
    if not portal:
        if "category" in args:
            records = records.filter(category__name__iexact=args["category"])
        if "team" in args:
            records = records.filter(team__name__iexact=args["team"])
        if "client" in args:
            records = records.filter(
                Q(client__name__iexact=args["client"])
                | Q(client__account_number__iexact=args["client"])
            )
        if "priority" in args:
            records = records.filter(priority=args["priority"])
        if "clock" in args:
            records = records.filter(clock_state=args["clock"])
        if "assignee" in args:
            name = args["assignee"]
            if name == "me":
                records = records.filter(assignee=context.user)
            elif name == "unassigned":
                records = records.filter(assignee=None)
            else:
                # Match the visible name without returning staff identifiers.
                full_name = Trim(Concat("assignee__first_name", Value(" "), "assignee__last_name"))
                records = records.alias(assigned_name=full_name).filter(assigned_name__iexact=name)
    rows, following = page(records.order_by("-updated_at", "-pk"), args["offset"], args["limit"])
    return Result([_ticket_row(context, row, portal) for row in rows], next_offset=following)


def _conversation(ticket, portal, data, args):
    query = ticket.entries.all()
    if portal:
        query = client_visible(query)
    else:
        query = query.filter(kind__in=(EntryKind.REPLY, EntryKind.NOTE))
    query = query.only("kind", "author_capacity", "body", "created_at", "withdrawn_at")

    def entry(row):
        item = {
            "url": data["url"],
            "kind": row.kind,
            "from": row.author_capacity,
            "body": row.body,
            "created_at": row.created_at.isoformat(),
        }
        if not portal:
            item["withdrawn"] = row.withdrawn_at is not None
        return item

    _related(data, args, "entries", query.order_by("created_at", "pk"), entry)


def _answers(ticket, portal, data, args):
    # Unlike the browser, never fetch patient values (even to mask them), keys,
    # superseded rows, reasons or raw item lists for output.
    query = FieldValue.objects.filter(
        filled_form__request=ticket,
        superseded_at=None,
        value__isnull=False,
        holds_patient_information=False,
        field__holds_patient_information=False,
    )
    if portal:
        query = query.filter(audience__in=CLIENT_SEES, field__audience__in=CLIENT_SEES)
    query = query.only("label", "kind", "value").order_by("position", "pk")

    def answer(row):
        return {
            "url": data["url"],
            "label": row.label,
            "answer": "\n".join(kinds.display(row.kind, row.value)),
        }

    _related(data, args, "answers", query, answer)


def _links(context, record, portal, data, args):
    if Disclosure.LINKS not in context.classes:
        return
    query = record.link_attachments.filter(
        is_person=False, link__is_person=False, removed_at=None
    ).select_related("link__system")
    fields = ["link__system__name", "link__record_type", "link__display_label"]
    if portal:
        query = query.filter(shown_to_client=True)
    else:
        fields.extend(
            ["link__system__base_url", "link__identifier", "link__identifier_scheme", "link__url"]
        )
    query = query.only(*fields)

    def reference(attachment):
        link = attachment.link
        row = {
            "url": data["url"],
            "system": link.system.name,
            "type": link.get_record_type_display(),
            "label": link.display_label,
        }
        if not portal:
            row.update(
                url=context.url("link_records:link-detail", link.pk),
                identifier=link.identifier,
                scheme=link.identifier_scheme,
            )
            if url_on_system_host(link.url, link.system.base_url):
                row["external_url"] = link.url
        return row

    _related(data, args, "links", query.order_by("added_at", "pk"), reference)


def _contact(contact):
    return {"name": contact.name, "email": contact.email, "phone": contact.phone}


def _get_ticket(context: Context, args: dict, *, portal: bool) -> Result:
    scope = _tickets(context, portal, detail=True).filter(number=args["number"].upper())
    ticket = scope.first()
    if ticket is None:
        raise Unavailable()
    data = _ticket_row(context, ticket, portal)
    data["revision"] = ticket.revision
    if Disclosure.TEXT in context.classes:
        data["client_reference"] = ticket.client_reference
        _conversation(ticket, portal, data, args)
        _answers(ticket, portal, data, args)
        if not portal:
            data["resolution"] = ticket.resolution_summary
            if ticket.is_complaint and (review := getattr(ticket, "complaint_review", None)):
                data["complaint"] = {
                    "decision": review.get_decision_display(),
                    "rationale": review.rationale,
                    "findings": review.findings,
                    "corrective_action_reference": review.corrective_action_reference,
                    "outcome_communicated_how": review.outcome_communicated_how,
                    "review_note": review.review_note,
                }
    if not portal and Disclosure.CONTACTS in context.classes:
        if ticket.contact_id:
            data["contact"] = _contact(ticket.contact)
        data["reported_by"] = ticket.reported_by
    _links(context, ticket, portal, data, args)
    # Related rows use separate statements. Discard the reading if the ticket
    # changed or left the caller's scope while assembling the detail.
    if not scope.filter(pk=ticket.pk, revision=ticket.revision).exists():
        raise Unavailable()
    return Result(data, record=ticket, ticket=ticket)


def _client_row(context, client):
    return {
        "url": context.url("clients:client-detail", client.pk),
        "client_id": client.pk,
        "name": client.name,
        "account_code": client.account_number,
        "active": client.is_active,
    }


def _search_clients(context: Context, args: dict) -> Result:
    records = staff_clients(context.user).only("name", "account_number", "is_active")
    if "query" in args:
        term = args["query"]
        records = records.filter(Q(name__icontains=term) | Q(account_number__icontains=term))
    rows, following = page(records.order_by("name", "pk"), args["offset"], args["limit"])
    return Result([_client_row(context, row) for row in rows], next_offset=following)


def _get_client(context: Context, args: dict) -> Result:
    fields = ["name", "account_number", "is_active", "revision"]
    site_fields = ["name", "code", "is_active"]
    if Disclosure.CONTACTS in context.classes:
        fields.extend(["phone", "email"])
        site_fields.append("phone")
    if Disclosure.TEXT in context.classes:
        fields.append("notes")
        site_fields.append("instructions")
    scope = staff_clients(context.user).filter(pk=args["client_id"]).only(*fields)
    client = scope.first()
    if client is None:
        raise Unavailable()
    data = _client_row(context, client)

    def site(row):
        item = {"url": data["url"], "name": row.name, "code": row.code, "active": row.is_active}
        if DeskAction.LOG in context.tools:
            item["site_id"] = row.pk
        if Disclosure.CONTACTS in context.classes:
            item["phone"] = row.phone
        if Disclosure.TEXT in context.classes:
            item["instructions"] = row.instructions
        return item

    order = ("-is_active", "name", "pk")
    _related(data, args, "sites", client.sites.only(*site_fields).order_by(*order), site)
    if Disclosure.CONTACTS in context.classes:
        data.update(email=client.email, phone=client.phone)
        _related(
            data,
            args,
            "contacts",
            client.contacts.order_by(*order),
            lambda c: {"url": data["url"], **_contact(c), "active": c.is_active, "role": c.role},
        )
    if Disclosure.TEXT in context.classes:
        data["notes"] = client.notes
    _links(context, client, False, data, args)
    if not scope.filter(revision=client.revision).exists():
        raise Unavailable()
    return Result(data, record=client)


def _service_menu(context: Context, args: dict) -> Result:
    _require_portal(context.user)
    fields = ["key", "client_label", "name"]
    if Disclosure.TEXT in context.classes:
        fields.append("description")
    templates = (
        portal_menu(context.user)
        .filter(category__is_restricted=False)
        .select_related(None)
        .only(*fields)
    )
    offset, limit = args["offset"], args["limit"]
    forms, following = page(templates, offset, limit)
    rows = []
    for form in forms:
        row = {"url": context.url("portal_forms:raise", form.key), "service": form.portal_label}
        if DeskAction.RAISE in context.tools:
            row["service_key"] = form.key
        if Disclosure.TEXT in context.classes:
            row["description"] = form.description
        rows.append(row)
    # The portal always ends its menu with a general form. Include it once,
    # even if it is the only item on the last page.
    if len(rows) == limit:
        following = offset + limit
    elif rows or offset == 0 or templates[offset - 1 : offset].exists():
        row = {"url": context.url("portal:request-create"), "service": "Something else"}
        if Disclosure.TEXT in context.classes:
            row["description"] = "Contact the laboratory about something else."
        rows.append(row)
    return Result(rows, next_offset=following)


# The same field declarations drive the assistant schema and the operator's list.
FACTS = Disclosure.FACTS
TEXT = Disclosure.TEXT
LINKS = Disclosure.LINKS
CONTACTS = Disclosure.CONTACTS


def _string(description, length):
    return {"type": "string", "description": description, "minLength": 1, "maxLength": length}


_NUMBER = {"number": _string("Exact ticket number, including REQ-.", 20)}
_FILTERS = {
    **_NUMBER,
    "status": {"type": "string", "enum": Status.values},
    **{
        f"{event}_{boundary}": {
            "type": "string",
            "description": f"Ticket {event} {meaning} this laboratory date (YYYY-MM-DD).",
            "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
            "maxLength": 10,
        }
        for event in ("created", "updated")
        for boundary, meaning in (("from", "on or after"), ("to", "on or before"))
    },
}
_STAFF_FILTERS = {
    **_FILTERS,
    "category": _string("Exact category name.", 120),
    "team": _string("Exact team name.", 80),
    "assignee": _string("Full name of the assignee, me or unassigned.", 301),
    "client": _string("Exact organization name or account code.", 160),
    "priority": {"type": "string", "enum": Priority.values},
    "clock": {"type": "string", "enum": list(CLOCK_STATES)},
}
_TICKET = {
    "url": Field("Ticket page", FACTS),
    "number": Field("Ticket number", FACTS),
    "status": Field("Status", FACTS),
    "category": Field("Category", FACTS),
    "site": Field("Site", FACTS),
    "created_at": Field("Raised", FACTS),
    "updated_at": Field("Last update", FACTS),
    "subject": Field("Subject", TEXT),
}
_PORTAL_TICKET = {**_TICKET, "status_label": Field("Portal status", FACTS)}
_STAFF_TICKET = {
    **_TICKET,
    "priority": Field("Priority", FACTS),
    "clock": Field("Service clock state", FACTS),
    "clock_due_at": Field("Next clock due", FACTS),
    "team": Field("Team", FACTS),
    "assigned": Field("Assigned", FACTS, "boolean"),
    "client": Field("Client organization", FACTS),
    "account_code": Field("Account code", FACTS),
    "is_complaint": Field("Complaint", FACTS, "boolean"),
}
_ENTRY = {
    "url": Field("Ticket page", TEXT),
    "kind": Field("Entry type", TEXT),
    "from": Field("Laboratory or client", TEXT),
    "body": Field("Message", TEXT),
    "created_at": Field("When written", TEXT),
}
_LINK = {
    "url": Field("Page showing the reference", LINKS),
    "system": Field("Source system", LINKS),
    "type": Field("Record type", LINKS),
    "label": Field("Reference label", LINKS),
}
_STAFF_LINKS = rows(
    "links",
    "External references",
    LINKS,
    {
        **_LINK,
        "identifier": Field("Record identifier", LINKS),
        "scheme": Field("Identifier scheme", LINKS),
        "external_url": Field("Address in source system", LINKS),
    },
)
_CONTACT = {
    "name": Field("Name", CONTACTS),
    "email": Field("Email", CONTACTS),
    "phone": Field("Phone", CONTACTS),
}
_DETAILS = {
    "revision": Field("Ticket revision", FACTS, "integer"),
    "client_reference": Field("Reference given by the client", TEXT),
    **rows(
        "answers",
        "Form answers",
        TEXT,
        {
            "url": Field("Ticket page", TEXT),
            "label": Field("Field label", TEXT),
            "answer": Field("Answer", TEXT),
        },
    ),
}
_STAFF_DETAILS = {
    **_STAFF_TICKET,
    **_DETAILS,
    **_STAFF_LINKS,
    **rows(
        "entries",
        "Replies and internal notes",
        TEXT,
        {
            **_ENTRY,
            "withdrawn": Field("Withdrawn from client view", TEXT, "boolean"),
        },
    ),
    "resolution": Field("Resolution", TEXT),
    "complaint": Field(
        "Complaint record",
        TEXT,
        "object",
        children={
            "decision": Field("Investigation decision", TEXT),
            "rationale": Field("Rationale", TEXT),
            "findings": Field("Findings and actions", TEXT),
            "corrective_action_reference": Field("Corrective action reference", TEXT),
            "outcome_communicated_how": Field("How the outcome was communicated", TEXT),
            "review_note": Field("Review note", TEXT),
        },
    ),
    "contact": Field("Client contact", CONTACTS, "object", children=_CONTACT),
    "reported_by": Field("Reported by", CONTACTS),
}
_PORTAL_DETAILS = {
    **_PORTAL_TICKET,
    **_DETAILS,
    **rows("entries", "Replies", TEXT, _ENTRY),
    **rows("links", "Shared references", LINKS, _LINK),
}
_CLIENT = {
    "url": Field("Organization page", FACTS),
    "client_id": Field("Organization ID", FACTS, "integer"),
    "name": Field("Organization name", FACTS),
    "account_code": Field("Account code", FACTS),
    "active": Field("Active", FACTS, "boolean"),
}
_CLIENT_DETAILS = {
    **_CLIENT,
    **_STAFF_LINKS,
    **rows(
        "sites",
        "Sites",
        FACTS,
        {
            "url": Field("Organization page", FACTS),
            "site_id": Field(
                "Site ID for logging a ticket", FACTS, "integer", requires_action=DeskAction.LOG
            ),
            "name": Field("Site name", FACTS),
            "code": Field("Site code", FACTS),
            "active": Field("Active", FACTS, "boolean"),
            "phone": Field("Phone", CONTACTS),
            "instructions": Field("Internal instructions", TEXT),
        },
    ),
    **rows(
        "contacts",
        "Contacts",
        CONTACTS,
        {
            **_CONTACT,
            "url": Field("Organization page", CONTACTS),
            "role": Field("Role", CONTACTS),
            "active": Field("Active", CONTACTS, "boolean"),
        },
    ),
    "phone": Field("Main phone", CONTACTS),
    "email": Field("General email", CONTACTS),
    "notes": Field("Internal notes", TEXT),
}
_OPEN = {**_NUMBER, **offsets("entries", "answers", "links")}
_ORDER = "Most recently updated first, then newest ticket first."
_DETAIL_ORDER = "Entries and links are oldest first. Answers follow the form order."


def _identifier(description):
    return {
        "type": "integer",
        "description": description,
        "minimum": 1,
        "maximum": 9223372036854775807,
    }


def _action(name, description, handler, *, required, optional=None, portal=False):
    arguments = {
        **required,
        "idempotency_key": {
            "type": "string",
            "description": "Choose a unique key per change. Retry with the same key and arguments. "
            "Use ASCII letters, digits, dots, underscores, colons or hyphens.",
            "minLength": 16,
            "maxLength": 128,
            "not": {"pattern": "[^a-zA-Z0-9._:-]"},
        },
    }
    return Tool(
        name.value,
        name.label,
        description,
        Group.TICKETS,
        "portal" if portal else "staff",
        {**arguments, **(optional or {})},
        {"number": _TICKET["number"], "revision": _DETAILS["revision"], "url": _TICKET["url"]},
        handler,
        required=tuple(arguments),
        action=True,
    )


def _change_ticket(name, description, handler, *, portal=False):
    detail = "portal_get_ticket" if portal else "get_ticket"
    arguments = {
        "number": {
            **_string(f"Exact ticket number from {detail}, including uppercase REQ-.", 20),
            "pattern": r"^REQ-[0-9]{6,16}(?![\s\S])",
        },
        "expected_revision": {
            "type": "integer",
            "description": f"Ticket revision from {detail}. Review any changes before retrying.",
            "minimum": 1,
            "maximum": 2147483647,
        },
    }
    if name != DeskAction.TAKE:
        audience = "the laboratory and client" if portal else "staff only"
        arguments["body"] = {
            **_string(f"Message for {audience}. Omit patient information.", 10000),
            "pattern": r"\S",
        }
    return _action(name, description, handler, required=arguments, portal=portal)


_ANSWERS = {
    "type": "object",
    "description": "Use field keys and values from portal_get_service. Send numbers as decimal "
    "strings and item quantities as integers keyed by item ID. Omit patient information.",
    "propertyNames": {"minLength": 1, "maxLength": 60},
    "additionalProperties": {
        "oneOf": [
            {"type": "string", "maxLength": 4000},
            {"type": "boolean"},
            {
                "type": "array",
                "items": {"type": "string", "maxLength": 120},
                "maxItems": 40,
                "uniqueItems": True,
            },
            {
                "type": "object",
                "propertyNames": {"pattern": "^[1-9][0-9]{0,18}$"},
                "additionalProperties": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": kinds.MAX_ITEM_QUANTITY,
                },
            },
        ]
    },
}


TOOLS = (
    _change_ticket(
        DeskAction.NOTE,
        "Append a permanent staff-only note to one unrestricted ticket, even if closed.",
        desk_actions.add_internal_note,
    ),
    _change_ticket(
        DeskAction.TAKE,
        "Assign one unrestricted ticket to yourself, replacing any previous assignee. "
        "You must belong to its team. Closed tickets cannot be reassigned.",
        desk_actions.take_ticket,
    ),
    _change_ticket(
        DeskAction.REPLY,
        "Send a client-visible reply to the laboratory on one unrestricted ticket you raised. "
        "It must be open or waiting on a third party. Use the portal if a reply would reopen it.",
        desk_actions.portal_reply,
        portal=True,
    ),
    _action(
        DeskAction.LOG,
        "Log a ticket for an active client organization with an internal note. "
        "The subject can be visible to clients. Omit patient information.",
        staff_intake.log_ticket,
        required={
            "client_id": _identifier("Active client organization ID."),
            "channel": {
                "type": "string",
                "enum": [c for c in Channel.values if c != Channel.PORTAL],
            },
            "category": _string("Category key from ticket_categories.", 60),
            "category_terms": _string("Routing and visibility token for that category.", 52),
            "subject": {**_string("Ticket subject.", 120), "pattern": r"\S"},
            "body": {**_string("Internal note for staff only.", 10000), "pattern": r"\S"},
        },
        optional={"site_id": _identifier("Active site ID for that organization.")},
    ),
    _action(
        DeskAction.RAISE,
        "Send a service request to the laboratory using a featured portal form. "
        "The subject, message and answers can be visible to other portal readers. "
        "Omit patient information.",
        portal_intake.portal_raise_ticket,
        required={
            "service_key": _string("Service key from portal_service_menu.", 60),
            "expected_definition": _string("Current form token from portal_get_service.", 64),
            "answers": _ANSWERS,
        },
        optional={
            "site_id": _identifier("Site ID from portal_get_service. Include when required."),
            "subject": _string("Ticket subject.", 120),
            "body": _string("Message for the laboratory.", 10000),
        },
        portal=True,
    ),
    Tool(
        "ticket_categories",
        "Find categories for logging a ticket",
        "List available categories with their default routing and visibility tokens.",
        Group.TICKETS,
        "staff",
        {},
        {
            "category": Field("Category key", FACTS),
            "name": Field("Category name", FACTS),
            "category_terms": Field("Routing and visibility token", FACTS),
            "complaint": Field("Complaint", FACTS, "boolean"),
            "team": Field("Default team", FACTS, nullable=True),
            "priority": Field("Default priority", FACTS),
        },
        staff_intake.ticket_categories,
        many=True,
        requires_action=DeskAction.LOG,
    ),
    portal_intake.SERVICE,
    Tool(
        "search_tickets",
        "Find tickets",
        f"Find unrestricted tickets in the staff queue. {_ORDER}",
        Group.TICKETS,
        "staff",
        _STAFF_FILTERS,
        _STAFF_TICKET,
        partial(_search_tickets, portal=False),
        many=True,
    ),
    Tool(
        "get_ticket",
        "Open a ticket",
        f"Read one unrestricted staff ticket. {_DETAIL_ORDER}",
        Group.TICKETS,
        "staff",
        _OPEN,
        _STAFF_DETAILS,
        partial(_get_ticket, portal=False),
        required=("number",),
    ),
    Tool(
        "search_clients",
        "Find client organizations",
        "List client organizations by name, then organization ID.",
        Group.CLIENTS,
        "staff",
        {"query": _string("Part of a name or account code.", 160)},
        _CLIENT,
        _search_clients,
        many=True,
    ),
    Tool(
        "get_client",
        "Open a client organization",
        "Read one organization. Sites and contacts are active first, then by name. "
        "Links are oldest first.",
        Group.CLIENTS,
        "staff",
        {
            "client_id": _identifier("Organization ID from search_clients."),
            **offsets("sites", "contacts", "links"),
        },
        _CLIENT_DETAILS,
        _get_client,
        required=("client_id",),
    ),
    Tool(
        "portal_search_tickets",
        "Find portal tickets",
        f"Find unrestricted tickets visible in the portal. {_ORDER}",
        Group.TICKETS,
        "portal",
        _FILTERS,
        _PORTAL_TICKET,
        partial(_search_tickets, portal=True),
        many=True,
    ),
    Tool(
        "portal_get_ticket",
        "Open a portal ticket",
        f"Read one unrestricted ticket as shown in the portal. {_DETAIL_ORDER}",
        Group.TICKETS,
        "portal",
        _OPEN,
        _PORTAL_DETAILS,
        partial(_get_ticket, portal=True),
        required=("number",),
    ),
    Tool(
        "portal_service_menu",
        "Read the service menu",
        "List available featured services in portal order, followed by the general form.",
        Group.TICKETS,
        "portal",
        {},
        {
            "url": Field("Service form page", FACTS),
            "service": Field("Service name", FACTS),
            "service_key": Field(
                "Service key for raising a ticket", FACTS, requires_action=DeskAction.RAISE
            ),
            "description": Field("Menu description", TEXT),
        },
        _service_menu,
        many=True,
    ),
)
