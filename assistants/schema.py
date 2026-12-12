"""One declaration for a tool's response schema, field list and disclosed values.

A missing classification is an error, including inside a list of related records.
Only declarations from application code are accepted. No policy accepts a schema
or executable instructions from a client or a record.
"""

from collections.abc import Callable, Mapping
from dataclasses import KW_ONLY, dataclass
from functools import cached_property

from django.urls import reverse
from jsonschema import Draft202012Validator

from .base import origin
from .models import DeskAction, Disclosure, Group


class Unavailable(Exception):
    """The same result for a missing record and one this connection may not read."""


@dataclass(frozen=True)
class Context:
    user: object
    classes: frozenset[str]
    connection_id: int | None = None
    tools: tuple[str, ...] = ()

    def url(self, route, *args, **kwargs):
        return origin() + reverse(route, args=args, kwargs=kwargs)


@dataclass(frozen=True)
class Result:
    data: dict | list[dict]
    _: KW_ONLY
    record: object = None
    ticket: object = None
    next_offset: int | None = None
    target: object = None


@dataclass(frozen=True)
class Field:
    label: str
    disclosure: str
    kind: str = "string"
    _: KW_ONLY
    many: bool = False
    children: Mapping[str, Field] | None = None
    nullable: bool = False

    def __post_init__(self):
        if self.disclosure not in Disclosure.values or not self.label:
            raise ValueError("Every output field needs a label and disclosure class.")
        if self.kind not in {"string", "integer", "boolean", "number", "object"}:
            raise ValueError("Choose a supported field type.")
        if self.kind == "object":
            _check(self.children)
        elif self.children is not None:
            raise ValueError("Only an object field has children.")

    def schema(self, classes):
        schema = (
            _object(self.children, classes) if self.children is not None else {"type": self.kind}
        )
        if self.many:
            schema = {"type": "array", "items": schema, "maxItems": 50}
        if self.nullable:
            schema["type"] = [schema["type"], "null"]
        return {**schema, "description": self.label}


def _check(fields):
    if not fields or not all(
        isinstance(name, str) and name and isinstance(field, Field)
        for name, field in fields.items()
    ):
        raise ValueError("Outputs must declare every field.")


def _object(fields, classes):
    return {
        "type": "object",
        "properties": {
            name: field.schema(classes)
            for name, field in fields.items()
            if field.disclosure in classes
        },
        "additionalProperties": False,
    }


def labels(fields, classes, prefix=""):
    for field in fields.values():
        if field.disclosure not in classes:
            continue
        yield f"{prefix}{field.label}"
        if field.children:
            yield from labels(field.children, classes, f"{prefix}{field.label} · ")


def _project(fields, row, classes, sent):
    if not isinstance(row, dict) or not row.keys() <= fields.keys():
        raise ValueError("A lookup returned an undeclared field.")
    data = {}
    for name, value in row.items():
        field = fields[name]
        if field.disclosure not in classes:
            continue
        sent.add(field.disclosure)
        if field.children and value is not None:
            value = (
                [_project(field.children, child, classes, sent) for child in value]
                if field.many
                else _project(field.children, value, classes, sent)
            )
        data[name] = value
    return data


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    group: str
    audience: str
    arguments: dict[str, dict]
    fields: dict[str, Field]
    handler: Callable[[Context, dict], Result | tuple[object, object]]
    _: KW_ONLY
    required: tuple[str, ...] = ()
    many: bool = False
    patient: bool = False
    action: bool = False

    def __post_init__(self):
        if self.group not in Group.values and not (self.name == "whoami" and self.group == ""):
            raise ValueError("Unknown lookup group.")
        if self.audience not in {"staff", "portal", "all"}:
            raise ValueError("Choose a lookup audience.")
        if not set(self.required).issubset(self.arguments):
            raise ValueError("Every required argument needs a schema.")
        if self.patient and (self.many or self.audience != "staff"):
            raise ValueError("A patient disclosure is a single value for a staff member.")
        _check(self.fields)
        if self.action != (self.name in DeskAction.values):
            raise ValueError("Every desk action needs its own permission.")
        if self.action and (
            self.patient
            or self.many
            or self.group != Group.TICKETS
            or self.audience == "all"
            or "idempotency_key" not in self.required
            or any(field.disclosure != Disclosure.FACTS for field in self.fields.values())
        ):
            raise ValueError(
                "An action needs one ticket, one audience, a key and a factual result."
            )

    @cached_property
    def input_schema(self):
        properties = self.arguments.copy()
        if self.many:
            properties.update(
                offset={"type": "integer", "minimum": 0, "maximum": 2147483647, "default": 0},
                limit={"type": "integer", "minimum": 1, "maximum": 50, "default": 25},
            )
        return {
            "type": "object",
            "properties": properties,
            "required": list(self.required),
            "additionalProperties": False,
        }

    @cached_property
    def validator(self):
        return Draft202012Validator(self.input_schema)

    def output_schema(self, classes):
        row = _object(self.fields, classes)
        if self.action:
            row["required"] = list(self.fields)
        if not self.many:
            return row
        return {
            "type": "object",
            "properties": {
                "items": {"type": "array", "items": row, "maxItems": 50},
                "next_offset": {"type": ["integer", "null"], "minimum": 0},
            },
            "required": ["items", "next_offset"],
            "additionalProperties": False,
        }

    def describe(self, classes):
        annotations = {"readOnlyHint": not self.action, "openWorldHint": False}
        if self.action:
            annotations.update(idempotentHint=True, destructiveHint=self.name == DeskAction.TAKE)
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "outputSchema": self.output_schema(classes),
            "annotations": annotations,
        }

    def project(self, result, classes):
        sent = set()
        if self.many:
            data = {
                "items": [_project(self.fields, row, classes, sent) for row in result.data],
                "next_offset": result.next_offset,
            }
        else:
            data = _project(self.fields, result.data, classes, sent)
        if not Draft202012Validator(self.output_schema(classes)).is_valid(data):
            # jsonschema's detailed ValidationError can contain the entire response.
            raise ValueError("The lookup output did not match its declaration.")
        return data, tuple(sorted(sent))
