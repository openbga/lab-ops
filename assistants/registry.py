"""The laboratory's settings and the person's approval restrict the same declarations.

Only authorize_call may supply a connection here. It holds the account, the policy
and the connection until the answer and its history are ready together.
"""

import json
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.views.decorators.debug import sensitive_variables

from accounts.roles import ROLE_LABELS, ROLES
from core import modules
from core.access import capacity_of
from core.models import AccessKind, AccessRecord
from core.request_logging import current_request_id
from desk.notifications import lab_name

from . import base, mutations, quality_tools, ticket_tools
from .models import OPTIONAL_CLASSES, Activity, Client, DeskAction, Disclosure, Group
from .schema import Context, Field, Result, Tool, Unavailable, labels


class UnknownTool(Exception):
    """Unknown or unavailable tools have the same protocol response."""


@dataclass(frozen=True)
class Offer:
    tools: tuple[str, ...]
    classes: tuple[str, ...]
    patient: bool
    descriptions: tuple[str, ...]
    actions: tuple[str, ...]


@dataclass(frozen=True)
class Invocation:
    result: dict
    outcome: str
    object_type: str = ""
    object_id: str = ""
    row_count: int | None = None
    classes: tuple[str, ...] = ()


def _whoami(context, arguments):
    user = context.user
    data = {
        "name": user.get_full_name() or user.get_username(),
        "laboratory": lab_name(),
        "tools": list(context.tools),
        "roles": [],
    }
    if user.client_id is not None:
        data["organization"] = user.client.name
    else:
        groups = set(user.groups.values_list("name", flat=True))
        data["roles"] = [ROLE_LABELS[role] for role in ROLES if role in groups]
    return Result(data)


def _patient(context, arguments):
    from .patient import read_value

    return read_value(context, arguments)


IDENTITY = Tool(
    "whoami",
    "See whose account this is",
    "Read the account name, roles, portal organization, laboratory and available tools.",
    "",
    "all",
    {},
    {
        "name": Field("Account holder", Disclosure.FACTS),
        "roles": Field("Roles", Disclosure.FACTS, many=True),
        "organization": Field("Portal organization", Disclosure.FACTS),
        "laboratory": Field("Laboratory", Disclosure.FACTS),
        "tools": Field("Available tools", Disclosure.FACTS, many=True),
    },
    _whoami,
)
PATIENT = Tool(
    "patient_value",
    "Read one patient value",
    "Read one named patient answer or one person-level key on one unrestricted ticket. "
    "Specify the field key for an answer or the system key for a person-level link.",
    Group.TICKETS,
    "staff",
    {
        "number": {
            "type": "string",
            "minLength": 1,
            "maxLength": 20,
            "description": "Exact ticket number.",
        },
        "kind": {"type": "string", "enum": ["answer", "person_key"]},
        "key": {
            "type": "string",
            "minLength": 1,
            "maxLength": 120,
            "description": "Field or system key, never the value.",
        },
    },
    {
        "value": Field("Named value", Disclosure.PATIENT),
        "url": Field("Ticket page", Disclosure.FACTS),
    },
    _patient,
    required=("number", "kind", "key"),
    patient=True,
)
TOOLS = (IDENTITY, *ticket_tools.TOOLS, *quality_tools.TOOLS, PATIENT)
AUDIENCES = {"staff": "Staff", "portal": "Portal", "all": "Staff and portal"}


def _classes(policy):
    return (Disclosure.FACTS, *(key for key in OPTIONAL_CLASSES if key in policy.classes))


def _groups(policy):
    return {
        group
        for group in Group
        if group in policy.groups and (group not in modules.MODULES or modules.is_enabled(group))
    }


def _enabled(tool, policy, groups, patient):
    return (
        policy.is_enabled
        and (not tool.group or tool.group in groups)
        and (tool.audience != "portal" or policy.allow_portal)
        and (not tool.patient or patient)
        and (not tool.action or tool.name in policy.actions)
        and (not tool.requires_action or tool.requires_action in policy.actions)
    )


def catalog(policy):
    """The field list in setup comes from the declarations used to build the answer."""
    groups = _groups(policy)
    classes = _classes(policy)
    patient = (
        Group.TICKETS in groups
        and Client.objects.filter(
            is_active=True, allow_patient=True, agreed_by__isnull=False, agreed_at__isnull=False
        )
        .exclude(agreement="")
        .exists()
    )
    actions = {
        tool.name for tool in TOOLS if tool.action and _enabled(tool, policy, groups, patient)
    }
    rows = []
    for tool in TOOLS:
        enabled = _enabled(tool, policy, groups, patient)
        visible = (*classes, Disclosure.PATIENT) if tool.patient else classes
        rows.append(
            {
                "name": tool.name,
                "title": tool.title,
                "audience": AUDIENCES[tool.audience],
                "group": Group(tool.group).label if tool.group else "Account",
                "enabled": enabled,
                "patient": tool.patient,
                "action": tool.action,
                "requires_action": tool.requires_action,
                "fields": list(labels(tool.fields, visible, actions)) if enabled else [],
            }
        )
    return rows


def _allowed(user, policy, client):
    """Both the consent page and a live call have already checked eligibility."""
    audience = "portal" if user.client_id is not None else "staff"
    groups = _groups(policy)
    patient = False
    if audience == "staff" and Group.TICKETS in groups and client.registration_id is not None:
        registration = Client.objects.filter(
            pk=client.registration_id,
            client_id=client.client_id,
            is_active=True,
            allow_patient=True,
        ).first()
        patient = base.patient_enabled(user, registration)
    return tuple(
        tool
        for tool in TOOLS
        if tool.audience in {"all", audience} and _enabled(tool, policy, groups, patient)
    )


def _offered(fields, classes):
    for field in fields.values():
        if field.disclosure in classes:
            yield field.disclosure
            if field.children:
                yield from _offered(field.children, classes)


def offer(user, policy, client, *, requested_actions=()):
    allowed = _allowed(user, policy, client)
    tools = tuple(tool for tool in allowed if not tool.action and not tool.requires_action)
    actions = tuple(tool.name for tool in allowed if tool.action and tool.name in requested_actions)
    classes = _classes(policy)
    available = {key for tool in tools for key in _offered(tool.fields, classes)}
    return Offer(
        tuple(tool.name for tool in tools),
        tuple(key for key in classes if key in available),
        PATIENT in tools,
        tuple(tool.title for tool in tools if not tool.patient),
        actions,
    )


def supporting_tools(approved_actions):
    """Record the current look-ups alongside their action when the person approves it."""
    return [tool.name for tool in TOOLS if tool.requires_action in approved_actions]


def _effective(connection, policy):
    tools = {
        tool.name: tool
        for tool in _allowed(connection.user, policy, connection)
        if tool.name in connection.tools
        and (not tool.patient or connection.patient)
        and (not tool.requires_action or tool.requires_action in connection.tools)
    }
    classes = frozenset(_classes(policy)).intersection(connection.classes)
    if Disclosure.FACTS not in classes or connection.ended_at:
        return {}, frozenset()
    return tools, classes


def _visible(tool, classes):
    return classes | {Disclosure.PATIENT} if tool.patient else classes


def list_tools(connection, policy):
    tools, classes = _effective(connection, policy)
    return [tool.describe(_visible(tool, classes), tools) for tool in tools.values()]


def _arguments(tool, raw):
    # JSON Schema considers 1.0 integral. Slices and object ids need actual integers.
    if not isinstance(raw, dict) or not tool.validator.is_valid(raw):
        raise ValidationError("Invalid arguments.")
    args = {}
    for name, value in raw.items():
        if isinstance(value, str):
            if "\x00" in value or any(0xD800 <= ord(char) <= 0xDFFF for char in value):
                raise ValidationError("Invalid string.")
        if isinstance(value, float) and tool.input_schema["properties"][name]["type"] == "integer":
            value = int(value)
        args[name] = value
    if tool.many:
        args.setdefault("offset", 0)
        args.setdefault("limit", 25)
    return args


def _access(connection, result, tool):
    target = result.target
    kind = AccessKind.TICKET
    if tool.patient:
        kind = {
            "request_forms.fieldvalue": AccessKind.PATIENT_ANSWER,
            "links.linkattachment": AccessKind.PERSON_KEY,
        }[target._meta.label_lower]
    AccessRecord.objects.create(
        account_id=connection.user_id,
        capacity=capacity_of(connection.user),
        kind=kind,
        ticket_id=result.ticket.pk,
        assistant_connection_id=connection.pk,
        object_type=target._meta.label_lower if target else "",
        object_id=str(target.pk) if target else "",
        request_ref=current_request_id(),
    )


def _error(outcome, message):
    return Invocation({"isError": True, "content": [{"type": "text", "text": message}]}, outcome)


@sensitive_variables()
def invoke(connection, policy, name, arguments):
    tools, classes = _effective(connection, policy)
    if not isinstance(name, str) or name not in tools:
        raise UnknownTool()
    tool = tools[name]
    context = Context(connection.user, _visible(tool, classes), connection.pk, tuple(tools))
    try:
        args = _arguments(tool, arguments)
    except ValidationError:
        what = "action" if tool.action else "look-up"
        return _error(Activity.Outcome.INVALID, f"Check the {what} arguments.")
    try:
        # Roll back the action or reveal if a subsequent authority or output check fails.
        with transaction.atomic():
            if tool.group in modules.MODULES:
                modules.lock_enabled(tool.group)
            if tool.action:
                result = mutations.execute(connection, tool, context, args)
            else:
                result = tool.handler(context, args)
            data, sent = tool.project(result, context.classes, tools)
            answer = {
                "content": [
                    {"type": "text", "text": json.dumps(data, ensure_ascii=False, allow_nan=False)}
                ],
                "structuredContent": data,
                "isError": False,
            }
            if result.ticket is not None or tool.patient:
                _access(connection, result, tool)
    except ValidationError as error:
        if not tool.action:
            return _error(Activity.Outcome.INVALID, "Check the look-up arguments.")
        # Service exceptions can contain record content. Only return fixed guidance.
        code = getattr(error, "code", None)
        if name == DeskAction.LOG and "category" in getattr(error, "error_dict", {}):
            code = "category_changed"
        message = {
            "category_changed": "Review the category in ticket_categories before retrying.",
            "form_changed": "The form changed. Review it in portal_get_service before retrying.",
            "form_retired": "Choose an available form from portal_service_menu.",
            "portal_required": "Complete this form in the portal. Do not send patient information.",
            "invalid_answers": "Check the answers against the fields in portal_get_service.",
            "invalid_site": "Check the sites in portal_get_service.",
            "stale": "The ticket changed. Read it again and review the change before retrying.",
            "key_reuse": "This key was used for another request. Check the original result.",
            "would_reopen": "A reply would reopen this ticket. Reply in the portal instead.",
        }.get(code, "The change was refused. Review the ticket on the site.")
        return _error(Activity.Outcome.INVALID, message)
    except Unavailable, Http404, PermissionDenied:
        return _error(Activity.Outcome.NOT_FOUND, "Record not found.")
    return Invocation(
        answer,
        Activity.Outcome.ALLOWED,
        object_type=result.record._meta.label_lower if result.record else "",
        object_id=str(result.record.pk) if result.record else "",
        row_count=len(data["items"]) if tool.many else None,
        classes=sent,
    )
