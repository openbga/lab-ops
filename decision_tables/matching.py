"""A unique hit across all columns. Refuse ambiguity at import, never pick by file order."""

from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db.backends.postgresql.psycopg_any import NumericRange

from request_forms.models import FieldKind
from routing.facts import Facts
from routing.fields import MULTIPLE

from .models import DecisionTableRow


def token(column, value=None, *, kind=None):
    """Empty matches even absent facts. Include the kind so a change of field
    type before the first ticket can never broaden the set of matching rows."""
    if value is None:
        return f"{column}:"
    return f"{column}:{kind}:{value}"


def matching_rows(version, facts: Facts):
    """An indexed intersection, including the wildcard for each input. A blank
    numeric cell is the unbounded range, the only range containing an absent value."""
    rows = DecisionTableRow.objects.filter(version=version)
    for name in version.columns:
        if name in version.number_columns:
            continue
        choices = [token(name)]
        kind = facts.kinds.get(name) if name.startswith("answer.") else FieldKind.CHOICE
        value = facts.get(name)
        if value is not None and kind is not None:
            values = value if kind in MULTIPLE else (value,)
            choices.extend(token(name, v, kind=kind) for v in values)
        rows = rows.filter(tokens__overlap=choices)
    for i, name in enumerate(version.number_columns):
        value = facts.get(name) if facts.kinds.get(name) == FieldKind.NUMBER else None
        exact = NumericRange(value, value, "[]") if value is not None else NumericRange()
        rows = rows.filter(**{f"ranges__{i}__contains": exact})
    return rows


def lookup(version, facts: Facts):
    """Internal to the rule pass. Its caller provides the version read under hold_rules."""
    try:
        return matching_rows(version, facts).select_related("team").get()
    except DecisionTableRow.DoesNotExist:
        return None


def _check_discrete(candidates, rows, name):
    # For each nonblank cell, only earlier rows with that value or a wildcard can match.
    seen = defaultdict(int)
    for i, row in enumerate(rows):
        value = row.cells[name]
        if value:
            candidates[i] &= seen[value] | seen[""]
        seen[value] |= 1 << i


def _check_ranges(candidates, rows, column):
    # Sweep closed intervals. At the lower end discard everything already ended.
    # At the upper end discard everything not yet started. Starts sort before
    # ends at a shared boundary. Wildcards start before, and end after, all points.
    endpoints = []
    started = ended = 0
    for i, row in enumerate(rows):
        interval = row.ranges[column]
        if interval.lower is None:
            started |= 1 << i
        else:
            endpoints.append((interval.lower, False, i))
            endpoints.append((interval.upper, True, i))
    for _, end, i in sorted(endpoints):
        if end:
            candidates[i] &= started
            ended |= 1 << i
        else:
            candidates[i] &= ~ended
            started |= 1 << i


def require_unique(rows, fields, number_columns):
    """One bit per earlier row that could still match. Bounded by the 10k-row file
    limit. Intersect whole sets instead of comparing 50 million pairs in Python."""
    candidates = [(1 << i) - 1 for i in range(len(rows))]
    for name, field in fields.items():
        # Distinct choices/items may both be present on one ticket.
        if name in number_columns or field.multiple:
            continue
        _check_discrete(candidates, rows, name)
        if not any(candidates):
            return
    for index in range(len(number_columns)):
        _check_ranges(candidates, rows, index)
        if not any(candidates):
            return
    for row, conflicts in zip(rows, candidates, strict=True):
        if conflicts:
            other = rows[conflicts.bit_length() - 1]
            raise ValidationError(
                f"Rows {other.number} and {row.number} overlap. "
                "Change the input cells so only one row can match a ticket."
            )
