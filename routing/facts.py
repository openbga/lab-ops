"""Read one immutable input for an entire pass over the rules.

The ticket service supplies a ticket in scope and holds it through the change. Never write
these facts into a log, a run, an audit payload or a ticket entry.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType

from django.core.exceptions import ValidationError
from django.core.validators import validate_slug
from django.db.models import F

from core.addresses import US_FORMAT
from desk.models import ServiceRequest
from request_forms import definition, kinds
from request_forms.models import FieldKind, FieldValue
from request_forms.protection import read as read_answer

from .fields import ANSWER_KINDS, CHANGE_FIELDS, MULTIPLE

type Value = str | bool | Decimal | frozenset[str] | None


@dataclass(frozen=True, repr=False, eq=False, slots=True)
class Facts(Mapping[str, Value]):
    """Keys absent for unavailable facts. None is the empty side of an actual change."""

    _data: Mapping[str, Value]
    kinds: Mapping[str, str]

    def __post_init__(self):
        object.__setattr__(self, "_data", MappingProxyType(dict(self._data)))
        object.__setattr__(self, "kinds", MappingProxyType(dict(self.kinds)))

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._data)

    def __getitem__(self, key):
        return self._data[key]


def _change(data, name, old, new):
    if old != new:
        data[f"from.{name}"] = old
        data[f"to.{name}"] = new


def sample_facts(data, catalog) -> Facts:
    """Check independent sample fields against the same vocabulary as the rule editor."""
    if not isinstance(data, Mapping):
        raise ValidationError("Enter sample values for the available fields.")
    result, answer_kinds, changes = {}, {}, set()
    for key, value in data.items():
        field = catalog.get(key)
        if field is None:
            raise ValidationError("Choose an available sample field.")
        if value in (None, "") or (field.multiple and value == []):
            continue
        if field.multiple:
            if not isinstance(value, list):
                raise ValidationError(f"Choose a list of values for {field.label}.")
            result[key] = frozenset(field.parse(item) for item in value)
        else:
            result[key] = field.parse(value)
        name = key.split(".", 1)[1] if field.change else key
        if field.change:
            changes.add(name)
        if name.startswith("answer."):
            answer_kinds[name] = field.kind
    for name in changes:
        old = result.pop(f"from.{name}", None)
        new = result.pop(f"to.{name}", None)
        if name in result and result[name] != new:
            raise ValidationError("The sample value must match the value it changed to.")
        if new is not None:
            result[name] = new
        _change(result, name, old, new)
    return Facts(result, answer_kinds)


def _stored_answers(ticket_id):
    # Exclude both current and captured patient marks, disallowed kinds, stale rows and
    # mismatched definitions in SQL, before fetching any answer. Keep a cleared row as
    # proof that a previously visible answer is now empty and still safe to test.
    answers = FieldValue.objects.filter(
        filled_form__request_id=ticket_id,
        superseded_at__isnull=True,
        holds_patient_information=False,
        field__holds_patient_information=False,
        field__template_id=F("filled_form__template_id"),
        field__kind=F("kind"),
        kind__in=ANSWER_KINDS,
    ).values_list("field_id", "kind", "value")
    return ((pk, kind, read_answer(value)) for pk, kind, value in answers)


def _intake_answers(template, values):
    """Accept a form service's validated rows or its cleaned values by key."""
    defn = template if isinstance(template, definition.Definition) else definition.read(template)
    rows = values is not None and not isinstance(values, Mapping)
    if rows:
        values = {
            (field.pk, field.kind): value
            for field, value in values
            if field.kind in ANSWER_KINDS and not field.holds_patient_information
        }
    for field in defn.value_fields():
        if field.holds_patient_information or field.kind not in ANSWER_KINDS:
            continue
        if rows:
            raw = values.get((field.pk, field.kind))
        else:
            items = None
            if field.kind == FieldKind.ITEMS:
                items = {item.pk: item for item in defn.orderable_items(field)}
            raw = kinds.normalize(field, (values or {}).get(field.key), items=items)
        yield field.pk, field.kind, raw


def _value(kind, raw):
    if raw is None:
        return None
    if kind == FieldKind.NUMBER:
        return Decimal(raw)
    if kind == FieldKind.ITEMS:
        raw = map(str, kinds.item_ids(raw))
    if kind in MULTIPLE:
        return frozenset(raw) or None
    return raw


def _saved(ticket):
    # Read directory attributes afresh. The caller's organization/site objects may have
    # been loaded before the transaction. Project only the columns the engine needs.
    return (
        ServiceRequest.objects.filter(pk=ticket.pk)
        .values(
            group=F("category__parent_id"),
            client_type=F("client__organization_type"),
            client_parent=F("client__parent_id"),
            client_state=F("client__state"),
            client_country=F("client__country"),
            site_kind=F("site__kind"),
            site_state=F("site__state"),
            site_country=F("site__country"),
            form=F("filled_form__template_id"),
        )
        .get()
    )


def _intake(ticket, template):
    client, site = ticket.client, ticket.site
    form = template.template if isinstance(template, definition.Definition) else template
    return {
        "group": ticket.category.parent_id,
        "client_type": client and client.organization_type,
        "client_parent": client and client.parent_id,
        "client_state": client and client.state,
        "client_country": client and client.country,
        "site_kind": site and site.kind,
        "site_state": site and site.state,
        "site_country": site and site.country,
        "form": form and form.pk,
    }


def ticket_facts(ticket, *, template=None, values=None, previous: Facts | None = None) -> Facts:
    """Take a snapshot after saving the ticket and its values, or from a prepared intake.

    A correction supplies the snapshot taken before the change. Never copy an old answer
    into a change if the current definition no longer permits the engine to read it.
    """
    if ticket.pk is not None:
        if template is not None or values is not None:
            raise ValueError("A saved ticket supplies its own form and answers.")
        attributes = _saved(ticket)
        answers = _stored_answers(ticket.pk) if attributes["form"] else ()
    else:
        attributes = _intake(ticket, template)
        answers = _intake_answers(template, values) if template else ()
    # State fields are US codes. Free-form foreign addresses may use the same letters.
    for address in ("client", "site"):
        if attributes.pop(f"{address}_country") not in US_FORMAT:
            del attributes[f"{address}_state"]
    attributes.update(
        country=ticket.country,
        region=ticket.region_id,
        laboratory=(
            ticket.team.laboratory_id
            if ticket.pk is None and ticket.team_id
            else ticket.laboratory_id
        ),
        category=ticket.category_id,
        client=ticket.client_id,
        site=ticket.site_id,
        channel=ticket.channel,
        priority=ticket.priority,
        team=ticket.team_id,
        status=ticket.status,
        assignee=ticket.assignee_id,
    )
    data = {key: str(value) for key, value in attributes.items() if value not in (None, "")}
    answer_kinds = {}
    for pk, kind, raw in answers:
        name = f"answer.{pk}"
        answer_kinds[name] = kind
        if (value := _value(kind, raw)) is not None:
            data[name] = value
    if previous is not None:
        for name in CHANGE_FIELDS:
            _change(data, name, previous.get(name), data.get(name))
        for name, kind in answer_kinds.items():
            if previous.kinds.get(name, kind) == kind:
                _change(data, name, previous.get(name), data.get(name))
    return Facts(data, answer_kinds)


def approval_facts(ticket, *, outcome, step_key) -> Facts:
    """Only the decision code and the pinned key enter the rule pass."""
    from approvals.runtime_models import HUMAN

    if outcome not in HUMAN or not isinstance(step_key, str) or len(step_key) > 60:
        raise ValidationError("Choose a decision and a step key.")
    validate_slug(step_key)
    facts = ticket_facts(ticket)
    return Facts({**facts, "approval_outcome": outcome, "approval_step": step_key}, facts.kinds)
