"""Preview and publish additional intake exceptions as one attributed change."""

import csv
import hashlib
import io
import json
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.crypto import constant_time_compare, salted_hmac

from core.concurrency import one_reading
from core.countries import country_code
from taxonomy.models import RequestCategory
from teams.models import Team

from . import placement, services
from .conditions import describe_conditions

MAX_BYTES = 1024 * 1024
MAX_ROWS = 1000
COLUMNS = ("name", "team", "country", "region", "category", "group", "field", "answer")
STALE = "The file, rules or destinations changed. Preview the file again."


@dataclass(frozen=True, slots=True)
class Row:
    line: int
    name: str
    criteria: str
    team: Team
    warning: str


@dataclass(frozen=True, slots=True)
class Preview:
    rows: tuple[Row, ...]
    digest: str


def _read(content):
    if not isinstance(content, bytes) or len(content) > MAX_BYTES:
        raise ValidationError("Choose a CSV file of at most 1 MiB.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError("Save the CSV file as UTF-8.") from exc
    if "\0" in text:
        raise ValidationError("Remove null characters from the CSV file.")
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = [cell.strip() for cell in next(reader, [])]
        if not {"name", "team"} <= set(header) <= set(COLUMNS) or len(set(header)) != len(header):
            raise ValidationError(
                "Include name and team. Use only the listed column names and use each once."
            )
        for number, cells in enumerate(reader, 1):
            if number > MAX_ROWS:
                raise ValidationError("Import no more than 1,000 rules at once.")
            if len(cells) != len(header):
                raise ValidationError(f"Line {reader.line_num} needs {len(header)} cells.")
            yield (
                reader.line_num,
                dict.fromkeys(COLUMNS, "")
                | dict(zip(header, (s.strip() for s in cells), strict=True)),
            )
    except csv.Error as exc:
        raise ValidationError(f"Check the CSV formatting near line {reader.line_num}.") from exc


def _decode(choices, content, active):
    categories = {c.key: pk for pk, c in choices.categories.items()}
    groups = {c.key: str(c.pk) for c in RequestCategory.objects.filter(parent=None, is_active=True)}
    regions = {name.casefold(): pk for pk, name in choices.catalog["region"].choices}
    teams = {team.slug: pk for pk, team in choices.teams.items()}
    keys = {row.key for _, row, _ in active}
    incoming, errors = [], []
    for line, cells in _read(content):
        try:
            country = country_code(cells["country"])
            if country is None:
                raise ValidationError("Choose an available country name or code.")
            data = {"name": cells["name"], "answer": cells["answer"], "country": country}
            for name, values in (
                ("category", categories),
                ("group", groups),
                ("team", teams),
                ("region", regions),
                ("field", choices.field_keys),
            ):
                cell = cells[name]
                if not cell:
                    continue
                code = values.get(cell.casefold() if name == "region" else cell)
                if not code:
                    raise ValidationError(f"Choose an available {name}.")
                data[name] = code
            if "team" not in data:
                raise ValidationError("Choose a team.")
            row = placement.Definition(**data)
            config = row.configuration(choices)
            if row.key in keys:
                raise ValidationError("Another placement rule already tests exactly these values.")
            keys.add(row.key)
            incoming.append((line, row, config))
        except ValidationError as exc:
            errors.append(f"Line {line}. {' '.join(exc.messages)}")
    if errors:
        raise ValidationError(errors)
    if not incoming:
        raise ValidationError("Include at least one placement rule after the headings.")
    return incoming


def _prepare(actor, content):
    choices = placement.directory(actor)
    active = placement._all_active()
    previous = [
        (-r.pk, placement.Definition.from_revision(r.current), r.current.conditions) for r in active
    ]
    incoming = _decode(choices, content, previous)
    # The database keys of existing rules precede the keys of all new ones. File
    # order breaks ties between the new ones, just as at publication.
    combined = previous + [(line, row, config["conditions"]) for line, row, config in incoming]
    combined.sort(key=lambda item: item[1].order)
    warnings = dict(placement._warnings(combined, choices))
    rows = tuple(
        Row(
            line,
            config["name"],
            describe_conditions(config["conditions"], choices.catalog),
            choices.teams[row.team],
            warnings.get(line, ""),
        )
        for line, row, config in incoming
    )
    # A renamed/reassigned team, a new head or a changed form definition must
    # never cause publication of a different decision than the operator saw.
    state = [
        actor.pk,
        hashlib.sha256(content).hexdigest(),
        services.ordering_key(active),
        choices.regions,
        [
            [
                config,
                display.criteria,
                display.team.name,
                display.team.laboratory_id,
                display.team.laboratory.name,
                display.warning,
            ]
            for display, (_, _, config) in zip(rows, incoming, strict=True)
        ],
    ]
    digest = salted_hmac(
        "ticket_rule.placement", json.dumps(state, sort_keys=True), algorithm="sha256"
    ).hexdigest()
    return Preview(rows, digest), active, [(row, config) for _, row, config in incoming]


def preview(*, actor, content):
    with one_reading():
        result, _, _ = _prepare(actor, content)
        return result


@transaction.atomic
def publish(*, actor, content, digest, reason):
    actor, reason = services._editor(actor, reason)
    result, active, rows = _prepare(actor, content)
    if not isinstance(digest, str) or not constant_time_compare(digest, result.digest):
        raise ValidationError(STALE)
    return len(placement._publish(active, rows, actor=actor, reason=reason))
