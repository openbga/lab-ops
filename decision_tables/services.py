"""Administrator preview, publication and export, and the rule engine's one-row lookup."""

import csv
import hashlib
import io
import json
from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, OuterRef, Q, TextField
from django.db.models.fields.json import KT
from django.db.models.functions import Cast
from django.utils.crypto import constant_time_compare, salted_hmac

from accounts.acting import acting_change
from accounts.roles import require_role
from clients.models import ClientSite
from core.audit import record_event
from core.concurrency import one_reading
from region_access.clients import staff_clients
from routing.locks import hold_rules

from .importing import MAX_BYTES, MAX_COLUMNS, MAX_ROWS, parse
from .matching import lookup
from .models import DecisionTable, DecisionTableRow, DecisionTableVersion

__all__ = [
    "MAX_BYTES",
    "MAX_COLUMNS",
    "MAX_ROWS",
    "export_version",
    "import_table",
    "lookup",
    "preview_import",
]

STALE = "The table or file changed. Preview the current file again before importing."


@dataclass(frozen=True)
class Difference:
    action: str
    before: int | None
    after: int | None
    old_team: int | None
    old_priority: str
    new_team: int | None
    new_priority: str


@dataclass(frozen=True)
class Preview:
    columns: list[str]
    outputs: list[str]
    row_count: int
    expected_version: int
    digest: str
    added: int
    changed: int
    removed: int
    unchanged: int
    differences: list[Difference]


def _admin(actor):
    current = get_user_model().objects.filter(pk=getattr(actor, "pk", None)).first()
    if current is None:
        raise PermissionDenied
    require_role(current, "admin")
    return current


def _table(name, table_id):
    name = name.strip() if isinstance(name, str) else ""
    if not name or len(name) > 120 or "\0" in name:
        raise ValidationError("Enter a table name of 1 to 120 characters.", code="name")
    if table_id is None:
        if DecisionTable.objects.filter(name__iexact=name).exists():
            raise ValidationError(
                "A table has this name. Open it to import another version.", code="name"
            )
        return DecisionTable(name=name)
    table = DecisionTable.objects.select_related("current_version").filter(pk=table_id).first()
    if table is None or table.name != name:
        raise ValidationError(STALE)
    return table


def restricted_versions(actor, versions):
    """Find whole versions with any nonblank code outside the reader's directory.

    Omitting a row would change the result of a round trip. Inactive clients and
    sites are still valid historical references when the reader can open them.
    """
    directory = staff_clients(actor)
    clients = directory.values_list(Cast("pk", TextField()), flat=True)
    sites = ClientSite.objects.filter(client__in=directory).values_list(
        Cast("pk", TextField()), flat=True
    )
    hidden_rows = (
        DecisionTableRow.objects.filter(version_id=OuterRef("pk"))
        .alias(
            organization_code=KT("cells__client"),
            parent_code=KT("cells__client_parent"),
            site_code=KT("cells__site"),
        )
        .filter(
            (Q(organization_code__gt="") & ~Q(organization_code__in=clients))
            | (Q(parent_code__gt="") & ~Q(parent_code__in=clients))
            | (Q(site_code__gt="") & ~Q(site_code__in=sites))
        )
    )
    return versions.filter(
        Exists(hidden_rows), columns__overlap=["client", "client_parent", "site"]
    )


def require_version_access(actor, version):
    if version and {"client", "client_parent", "site"}.intersection(version.columns):
        versions = DecisionTableVersion.objects.filter(pk=version.pk)
        if restricted_versions(actor, versions).exists():
            raise PermissionDenied


def _version_number(table):
    return table.current_version.number if table.current_version_id else 0


def _digest(actor, table, content, parsed):
    # Bind the preview to one actor, file, destination, version and field types.
    # Publication revalidates every identifier and code against the current catalog.
    state = [
        actor.pk,
        table.pk,
        table.name,
        table.current_version_id,
        hashlib.sha256(content).hexdigest(),
        [field.kind for field in parsed.fields.values()],
    ]
    return salted_hmac("decision_table.preview", json.dumps(state), algorithm="sha256").hexdigest()


def _compare(previous, parsed):
    def key(row, columns):
        return tuple(sorted((name, row.cells[name]) for name in columns))

    def change(action, before=None, after=None):
        if len(differences) < 20:
            differences.append(
                Difference(
                    action,
                    before.number if before else None,
                    after.number if after else None,
                    before.team_id if before else None,
                    before.priority if before else "",
                    after.team_id if after else None,
                    after.priority if after else "",
                )
            )

    remaining = {}
    if previous:
        prior_rows = previous.rows.order_by("number").values_list(
            "number", "team_id", "priority", "cells", named=True
        )
        remaining = {key(row, previous.columns): row for row in prior_rows.iterator()}
    added = changed = unchanged = 0
    differences = []
    for row in parsed.rows:
        before = remaining.pop(key(row, parsed.fields), None)
        if before is None:
            change("Added", after=row)
            added += 1
        elif (before.team_id, before.priority) != (row.team_id, row.priority):
            change("Changed", before, row)
            changed += 1
        else:
            unchanged += 1
    for row in remaining.values():
        change("Removed", before=row)
    return added, changed, len(remaining), unchanged, differences


def preview_import(*, actor, name, content, table_id=None):
    """Compare by input cells. Moving a row alone changes no decision."""
    with one_reading():
        actor = _admin(actor)
        table = _table(name, table_id)
        require_version_access(actor, table.current_version)
        parsed = parse(content, actor=actor)
        return Preview(
            list(parsed.fields),
            parsed.outputs,
            len(parsed.rows),
            _version_number(table),
            _digest(actor, table, content, parsed),
            *_compare(table.current_version, parsed),
        )


@acting_change
def import_table(*, actor, name, content, reason, expected_version, digest, table_id=None):
    """Publish all rows and the attributed event under the same lock as rule edits."""
    _admin(actor)
    hold_rules(writing=True)
    actor = _admin(actor)
    table = _table(name, table_id)
    reason = reason.strip() if isinstance(reason, str) else ""
    if not reason or "\0" in reason:
        raise ValidationError("Give a reason for this import.")
    if len(reason) > 2000:
        raise ValidationError("Keep the reason to 2,000 characters.")
    if type(expected_version) is not int or expected_version != _version_number(table):
        raise ValidationError(STALE)
    require_version_access(actor, table.current_version)
    parsed = parse(content, actor=actor)
    if not constant_time_compare(digest, _digest(actor, table, content, parsed)):
        raise ValidationError(STALE)
    if not table.pk:
        table.save()
    version = DecisionTableVersion.objects.create(
        table=table,
        number=expected_version + 1,
        columns=list(parsed.fields),
        outputs=parsed.outputs,
        number_columns=parsed.number_columns,
        row_count=len(parsed.rows),
        actor=actor,
        reason=reason,
    )
    for row in parsed.rows:
        row.version = version
    DecisionTableRow.objects.bulk_create(parsed.rows, batch_size=500)
    table.current_version = version
    table.save(update_fields=["current_version"])
    record_event(
        actor=actor,
        action="decision_table.imported",
        obj=table,
        before={"version": expected_version} if expected_version else {},
        after={
            "name": table.name,
            "version": version.number,
            "version_id": version.pk,
            "rows": version.row_count,
            "columns": version.columns,
            "outputs": version.outputs,
        },
        reason=reason,
    )
    return version


def export_version(*, actor, version_id):
    """Use the recorded codes, independent of any later changes to the catalog."""
    with one_reading():
        actor = _admin(actor)
        version = DecisionTableVersion.objects.filter(pk=version_id).first()
        if version is None:
            raise ValidationError("Choose an existing table version.")
        require_version_access(actor, version)
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=version.columns + version.outputs)
        writer.writeheader()
        writer.writerows(version.rows.order_by("number").values_list("cells", flat=True).iterator())
        return stream.getvalue().encode("utf-8")
