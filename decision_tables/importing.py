"""Validate a whole, bounded CSV before writing anything. Use the rule editor's
vocabulary, including its exclusions of patient-marked and free-text answers."""

import csv
import io
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db.backends.postgresql.psycopg_any import NumericRange

from request_forms.models import FieldKind
from routing.fields import load_catalog
from taxonomy.choices import Priority
from teams.models import Team

from .matching import require_unique, token
from .models import DecisionTableRow

MAX_BYTES = 4 * 1024 * 1024
MAX_ROWS = 10_000
MAX_COLUMNS = 64
OUTPUTS = ("team", "set_priority")


@dataclass
class Parsed:
    fields: dict
    outputs: list[str]
    number_columns: list[str]
    rows: list[DecisionTableRow]


def is_formula_like(value):
    """Discrete cells are safe to export again without rewriting choice labels."""
    return value.strip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))


def _interval(field, text):
    if not text:
        return NumericRange()
    start, separator, stop = text.partition("..")
    lower = field.parse(start.strip())
    upper = field.parse(stop.strip()) if separator else lower
    if upper < lower:
        raise ValidationError("The end of the range must be at least its start.")
    return NumericRange(lower, upper, "[]")


def _read(content):
    if not isinstance(content, bytes) or len(content) > MAX_BYTES:
        raise ValidationError("Choose a CSV file of at most 4 MiB.")
    try:
        text = content.decode("utf-8-sig")
        if "\0" in text:
            raise ValidationError("Remove null characters from the CSV file.")
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        headings = [name.strip() for name in next(reader, [])]
        if not headings or "" in headings or len(set(headings)) != len(headings):
            raise ValidationError("Use a header row with a different name for every column.")
        if len(headings) > MAX_COLUMNS + len(OUTPUTS):
            raise ValidationError(f"Use no more than {MAX_COLUMNS} input columns.")
        records = []
        for number, row in enumerate(reader, 2):
            if len(records) == MAX_ROWS:
                raise ValidationError("Import no more than 10,000 data rows.")
            if len(row) != len(headings):
                raise ValidationError(f"Row {number} needs {len(headings)} cells.")
            records.append(dict(zip(headings, (cell.strip() for cell in row), strict=True)))
    except UnicodeDecodeError as exc:
        raise ValidationError("Save the CSV file as UTF-8.") from exc
    except csv.Error as exc:
        raise ValidationError(f"Check the CSV formatting near line {reader.line_num}.") from exc
    if not records:
        raise ValidationError("Include at least one data row after the headings.")
    return headings, records


def _row(number, cells, fields, number_columns, teams):
    team = cells.get("team", "")
    priority = cells.get("set_priority", "")
    if team and team not in teams:
        raise ValidationError(f"Row {number}, team needs an active team ID.")
    if priority and priority not in Priority.values:
        raise ValidationError(f"Row {number}, set_priority needs a valid priority code.")
    if not (team or priority):
        raise ValidationError(f"Row {number} needs a team, a priority or both.")

    tokens, ranges = [], {}
    for name, field in fields.items():
        text = cells[name]
        try:
            if field.kind == FieldKind.NUMBER:
                ranges[name] = _interval(field, text)
            else:
                # A choice defined on a form could itself be a spreadsheet formula.
                if is_formula_like(text):
                    raise ValidationError("Spreadsheet formulas are not allowed.")
                value = field.parse(text) if text else None
                tokens.append(token(name, value, kind=field.kind))
        except ValidationError as exc:
            raise ValidationError(f"Row {number}, {name}. {exc.messages[0]}") from exc

    return DecisionTableRow(
        number=number,
        cells=cells,
        team_id=teams.get(team),
        priority=priority,
        tokens=tokens,
        ranges=[ranges[name] for name in number_columns],
    )


def parse(content, *, actor):
    headings, records = _read(content)
    outputs = [name for name in headings if name in OUTPUTS]
    columns = [name for name in headings if name not in OUTPUTS]
    if not outputs:
        raise ValidationError("Include a team or set_priority output column.")
    if not 1 <= len(columns) <= MAX_COLUMNS:
        raise ValidationError(f"Use between 1 and {MAX_COLUMNS} input columns.")
    catalog = load_catalog(actor=actor)
    for position, name in enumerate(headings, 1):
        if name not in OUTPUTS and name not in catalog:
            raise ValidationError(f"Column {position} needs an available input or output name.")
    fields = {name: catalog[name] for name in columns}
    # The first interval in the array has a GiST index.
    numbers = sorted(
        [name for name in columns if fields[name].kind == FieldKind.NUMBER],
        key=lambda name: len({record[name] for record in records}),
        reverse=True,
    )
    teams = {str(pk): pk for pk in Team.objects.filter(is_active=True).values_list("pk", flat=True)}
    rows = [_row(i, cells, fields, numbers, teams) for i, cells in enumerate(records, 2)]
    require_unique(rows, fields, numbers)
    return Parsed(fields, outputs, numbers, rows)
