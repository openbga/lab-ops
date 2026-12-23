"""Bounded all/any conditions shared by ticket events and sample decisions.

The catalog is the allowlist on save. At run time the engine sees only the facts the
event reader supplies, never the choices or the effects of an earlier action. Adding
another dimension such as region needs a catalog entry and a ticket fact, not another
interpreter. An answer test stores its kind so a definition changed before its first
use cannot reinterpret a published test.
"""

import operator
from dataclasses import dataclass

from django.core.exceptions import ValidationError

from request_forms.models import FieldKind

from .facts import Facts
from .fields import ANSWER_KINDS, MULTIPLE, directory_available, number
from .fields import Field as Field
from .fields import load_catalog as load_catalog

MAX_TESTS = 50
MAX_VALUES = 100
OPERATOR_LABELS = {
    "eq": "is",
    "in": "is one of",
    "gt": "is greater than",
    "gte": "is at least",
    "lt": "is less than",
    "lte": "is at most",
    "empty": "is empty",
}
_COMPARISONS = {
    "eq": operator.eq,
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
}


@dataclass(frozen=True, slots=True)
class _Test:
    key: str
    name: str  # The field without a change direction
    kind: str | None
    op: str
    values: tuple[str, ...]

    @classmethod
    def read(cls, test):
        if not isinstance(test, dict) or set(test) not in (
            {"field", "op", "value"},
            {"field", "op", "value", "kind"},
        ):
            raise ValidationError("Give each condition a field, a comparison and a value.")
        key, op, raw = test["field"], test["op"], test["value"]
        if not isinstance(key, str) or not isinstance(op, str) or op not in OPERATOR_LABELS:
            raise ValidationError("Choose an available field and comparison.")
        change = key.startswith(("from.", "to."))
        name = key.split(".", 1)[1] if change else key
        kind = test.get("kind")
        if "kind" in test and (
            not name.startswith("answer.") or not isinstance(kind, str) or kind not in ANSWER_KINDS
        ):
            raise ValidationError("Choose a supported answer type.")
        if op == "in":
            if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_VALUES:
                raise ValidationError(f"Choose between 1 and {MAX_VALUES} values.")
            values = tuple(raw)
        elif op == "empty":
            if not change or raw != "":
                raise ValidationError("Only a change can be tested for an empty value.")
            values = ()
        else:
            values = (raw,)
        if any(not isinstance(value, str) or not value for value in values):
            raise ValidationError("Choose a value for each comparison.")
        return cls(key, name, kind, op, values)

    def field(self, catalog):
        field = catalog.get(self.key)
        if field is None or (self.kind is not None and self.kind != field.kind):
            raise ValidationError("A field is unavailable or has changed type. Choose it again.")
        if self.op not in field.operators:
            raise ValidationError(f"Choose a comparison for {field.label}.")
        for value in self.values:
            field.parse(value)
        return field

    def matches(self, facts):
        if self.key not in facts:
            return False
        kind = FieldKind.CHOICE
        if self.name.startswith("answer."):
            kind = facts.kinds.get(self.name)
            if kind not in ANSWER_KINDS or (self.kind is not None and self.kind != kind):
                return False
        actual = facts[self.key]
        if self.op == "empty":
            return actual is None
        if actual is None:
            return False
        if kind == FieldKind.NUMBER:
            compare = _COMPARISONS.get(self.op)
            return compare is not None and compare(actual, number(self.values[0]))
        if kind in (FieldKind.YES_NO, FieldKind.CONFIRMATION):
            return self.op == "eq" and self.values[0] == ("yes" if actual else "no")
        if self.op not in ("eq", "in"):
            return False
        if kind in MULTIPLE:
            return not actual.isdisjoint(self.values)
        return actual in self.values


def _walk(data, leaf, group):
    """One grammar for saving, describing and evaluating, including the nesting limit."""
    count = 0

    def visit(node, inner=False):
        nonlocal count
        if not isinstance(node, dict) or set(node) not in ({"all"}, {"any"}):
            raise ValidationError("Choose whether all or any conditions must match.")
        mode, children = next(iter(node.items()))
        if not isinstance(children, list) or (not children and (inner or mode == "any")):
            raise ValidationError("Add a condition to the group.")
        results = []
        for child in children:
            if isinstance(child, dict) and ("all" in child or "any" in child):
                if inner:
                    raise ValidationError("A group can contain just one level of groups.")
                results.append(visit(child, inner=True))
            else:
                count += 1
                if count > MAX_TESTS:
                    raise ValidationError(f"Use at most {MAX_TESTS} conditions.")
                results.append(leaf(_Test.read(child)))
        return group(mode, results)

    return visit(data)


def validate_conditions(data, catalog):
    """Return a fresh JSON value or raise ValidationError without quoting the input."""

    def validate(test):
        field = test.field(catalog)
        value = list(test.values) if test.op == "in" else next(iter(test.values), "")
        result = {"field": test.key, "op": test.op, "value": value}
        if test.name.startswith("answer."):
            result["kind"] = field.kind
        return result

    return _walk(data, validate, lambda mode, children: {mode: children})


def directory_conditions_available(actor, data):
    """A replacement must account for every organization and site on the existing rule."""
    clients, sites = set(), set()

    def collect(test):
        if test.name in ("client", "client_parent"):
            clients.update(test.values)
        elif test.name == "site":
            sites.update(test.values)

    _walk(data, collect, lambda *_: None)
    return directory_available(actor, clients, sites)


def test_fields(data):
    """Field codes used by a previously validated condition tree."""
    names = set()
    _walk(data, lambda test: names.add(test.key), lambda *_: None)
    return frozenset(names)


test_fields.__test__ = False  # imported by pytest suites as a helper


def _combine(mode, results):
    return all(results) if mode == "all" else any(results)


def matches(data, facts: Facts) -> bool:
    """Only evaluate an event reader's projection, never an arbitrary model or dictionary."""
    if not isinstance(facts, Facts):
        raise TypeError("Read ticket or sample facts before evaluating a rule.")
    try:
        return _walk(data, lambda test: test.matches(facts), _combine)
    except ValidationError:
        # Unsupported syntax in a stored revision cannot authorize an action.
        return False


def _list_label(label):
    # Keep a comma inside one choice distinct from a separator, as in the logic tree.
    if "," in label or '"' in label:
        return '"' + label.replace('"', '""') + '"'
    return label


def describe_conditions(data, catalog):
    """Use available labels only, even for a revision referring to a now protected field."""

    def describe(test):
        try:
            field = test.field(catalog)
        except ValidationError:
            return "Unavailable condition"
        if test.op == "empty":
            return f"{field.label} no value"
        comparison = OPERATOR_LABELS[test.op]
        if field.change:
            comparison = {"eq": "", "in": "one of"}.get(test.op, comparison.removeprefix("is "))
        elif field.multiple:
            comparison = "includes" if test.op == "eq" else "includes any of"
        if test.op == "in":
            labels = ", ".join(_list_label(field.display(value)) for value in test.values)
        else:
            labels = field.display(test.values[0])
        return " ".join(part for part in (field.label, comparison, labels) if part)

    def describe_group(mode, parts):
        if not parts:
            return "Every ticket"
        if len(parts) == 1:
            return parts[0]
        return "(" + (" and " if mode == "all" else " or ").join(parts) + ")"

    try:
        return _walk(data, describe, describe_group)
    except ValidationError:
        return "Unavailable condition"


def may_match_restricted(data, restricted):
    """Could a rule cover a restricted category?

    `restricted` contains (category id, group id) pairs for the whole page. Only a test
    that rules out the ticket's current category or group can remove the warning.
    """
    for category_id, group_id in restricted:
        current = {"category": str(category_id), "group": str(group_id)}

        def possible(test, current=current):
            if test.name not in current or test.key.startswith("from."):
                return True
            return current[test.name] in test.values

        try:
            if _walk(data, possible, _combine):
                return True
        except ValidationError:
            return True
    return False
