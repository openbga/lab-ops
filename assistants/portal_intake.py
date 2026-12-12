"""A portal account's featured service forms, read and submitted from one definition."""

from itertools import islice

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Window
from django.views.decorators.debug import sensitive_variables

from clients.portal import current_access
from desk.models import Channel, EntryKind
from desk.portal_scope import portal_sites, site_required
from request_forms import definition, kinds, services
from request_forms.models import CHOICE_KINDS, FieldKind, RequestTemplate
from request_forms.selectors import portal_menu

from .models import DeskAction, Disclosure, Group
from .schema import Field, Result, Tool, Unavailable, offsets, page, rows


def _service(user, key):
    if current_access(user) is None:
        raise Unavailable()
    try:
        return portal_menu(user).get(key=key, category__is_restricted=False)
    except RequestTemplate.DoesNotExist:
        raise Unavailable() from None


def _question(field, text):
    data = {
        "key": field.key,
        "label": field.label,
        "kind": field.kind,
        "required": field.required,
    }
    if text:
        data["help_text"] = field.help_text
    if field.kind in CHOICE_KINDS:
        data["choices"] = field.choices  # at most 40 choices per field
    elif field.kind in kinds.TEXT_LIMITS:
        data["max_length"] = kinds.TEXT_LIMITS[field.kind]
    elif field.kind == FieldKind.NUMBER:
        control = kinds.form_field(field)
        data.update(max_digits=control.max_digits, decimal_places=control.decimal_places)
        if field.min_value is not None:
            data["min_value"] = str(field.min_value)
        if field.max_value is not None:
            data["max_value"] = str(field.max_value)
    return data


def _items(defn, fields):
    for field in fields:
        if field.kind == FieldKind.ITEMS:
            for item in defn.orderable_items(field):
                yield {
                    "field_key": field.key,
                    "item_id": item.pk,
                    "name": item.name,
                    "code": item.code,
                    "unit": item.unit,
                    "max_quantity": min(
                        item.max_quantity or kinds.MAX_ITEM_QUANTITY, kinds.MAX_ITEM_QUANTITY
                    ),
                }


def portal_get_service(context, args):
    user = context.user
    defn = definition.read(_service(user, args["service_key"]))
    template = defn.template
    if not services.offered_in_portal(defn, user):
        raise Unavailable()
    fields = services.assistant_fields(defn, user)
    data = {
        "service_key": template.key,
        "label": template.portal_label,
        "url": context.url("portal_forms:raise", template.key),
        "portal_required": fields is None,
    }
    if fields is None:
        return Result(data, record=template)

    text = Disclosure.TEXT in context.classes
    if text:
        data["instructions"] = template.instructions
    data["expected_definition"] = defn.token
    # As on the portal page, take the requirement and the offered sites from
    # the same reading, including when only the last site is on this page.
    offered = portal_sites(user).only("name", "code").annotate(total=Window(Count("pk")))
    sites, more_sites = page(offered, args.get("sites_offset", 0), 50)
    data["site_required"] = site_required(user, site_count=sites[0].total if sites else None)
    data["sites"] = [{"site_id": site.pk, "name": site.name, "code": site.code} for site in sites]
    if more_sites is not None:
        data["sites_next_offset"] = more_sites
    questions, more_fields = page(list(fields.values()), args.get("fields_offset", 0), 50)
    data["fields"] = [_question(field, text) for field in questions]
    if more_fields is not None:
        data["fields_next_offset"] = more_fields
    # A catalog can serve several questions. Page across them without materializing
    # every combination, independently of the current page of fields.
    offset = args.get("items_offset", 0)
    items = list(islice(_items(defn, fields.values()), offset, offset + 51))
    data["items"] = items[:50]
    if len(items) > 50:
        data["items_next_offset"] = offset + 50
    return Result(data, record=template)


@sensitive_variables()
def portal_raise_ticket(context, args):
    if not context.connection_id:
        raise Unavailable()
    user = context.user
    template = _service(user, args["service_key"])
    site = None
    if "site_id" in args:
        site = portal_sites(user).filter(pk=args["site_id"]).first()
        if site is None:
            raise ValidationError("Choose an available site.", code="invalid_site")
    try:
        return services.create_request_with_form(
            actor=user,
            assistant_connection_id=context.connection_id,
            template=template,
            expected_definition=args["expected_definition"],
            values=args["answers"],
            site=site,
            subject=args.get("subject", ""),
            first_entry_body=args.get("body", ""),
            first_entry_kind=EntryKind.REPLY,
            channel=Channel.PORTAL,
        )
    except PermissionDenied:
        raise Unavailable() from None
    except ValidationError as exc:
        if "site" in getattr(exc, "error_dict", {}):
            raise ValidationError("Choose an available site.", code="invalid_site") from None
        raise


FACTS = Disclosure.FACTS
SERVICE = Tool(
    "portal_get_service",
    "Read a service form",
    "Read the questions, catalog items and sites for one service. If portal_required is true, "
    "open the form in the portal. Otherwise use the current token for portal_raise_ticket. "
    "Use YYYY-MM-DD, HH:MM or YYYY-MM-DDTHH:MM in laboratory time. Send yes_no and "
    "confirmation as booleans, multiple_choice as a list and numbers as plain decimal strings.",
    Group.TICKETS,
    "portal",
    {
        "service_key": {"type": "string", "minLength": 1, "maxLength": 60},
        **offsets("fields", "items", "sites"),
    },
    {
        "service_key": Field("Service key", FACTS),
        "label": Field("Service name", FACTS),
        "url": Field("Service form page", FACTS),
        "portal_required": Field("Must be completed in the portal", FACTS, "boolean"),
        "instructions": Field("Form instructions", Disclosure.TEXT),
        "expected_definition": Field("Form definition token", FACTS),
        "site_required": Field("Site required", FACTS, "boolean"),
        **rows(
            "sites",
            "Available sites",
            FACTS,
            {
                "site_id": Field("Site ID", FACTS, "integer"),
                "name": Field("Name", FACTS),
                "code": Field("Code", FACTS),
            },
        ),
        **rows(
            "fields",
            "Questions",
            FACTS,
            {
                "key": Field("Field key", FACTS),
                "label": Field("Label", FACTS),
                "kind": Field("Answer type", FACTS),
                "required": Field("Required", FACTS, "boolean"),
                "help_text": Field("Help text", Disclosure.TEXT),
                "choices": Field("Choices", FACTS, many=True),
                "max_length": Field("Maximum length", FACTS, "integer"),
                "max_digits": Field("Maximum digits", FACTS, "integer"),
                "decimal_places": Field("Maximum decimal places", FACTS, "integer"),
                "min_value": Field("Minimum value", FACTS),
                "max_value": Field("Maximum value", FACTS),
            },
        ),
        **rows(
            "items",
            "Catalog items",
            FACTS,
            {
                "field_key": Field("Field key", FACTS),
                "item_id": Field("Item ID", FACTS, "integer"),
                "name": Field("Name", FACTS),
                "code": Field("Code", FACTS),
                "unit": Field("Unit", FACTS),
                "max_quantity": Field("Maximum quantity", FACTS, "integer"),
            },
        ),
    },
    portal_get_service,
    required=("service_key",),
    requires_action=DeskAction.RAISE,
)
