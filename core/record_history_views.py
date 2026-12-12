"""Authorized record history and private, attributed exports."""

import csv
from functools import wraps
from hashlib import file_digest
from io import TextIOWrapper
from tempfile import TemporaryFile
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import FileResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import Resolver404, resolve
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from accounts.acting import holding
from dataimport.importing import FORMULA_STARTS
from locations.timezones import reader_zone

from . import access, history
from .audit import record_event
from .concurrency import one_reading, reading_account
from .lab_profile_views import menu_reading
from .models import AccessKind
from .modules import lock_enabled, module_view
from .record_history_forms import RevisionComparison
from .signing_policy import KIND_LABELS
from .templatetags.navigation import ITEMS, ROUTE_ITEMS

EXPORT_ACTION = "record_history.exported"
EXPORT_REFUSAL = "A signature could not be verified. Export was refused."
FORMULA_LEADS = (*FORMULA_STARTS, "\n")
TICKET_FORM_SCOPE = "This history shows non-patient ticket form answers and their corrections."

CSV_COLUMNS = (
    "Row type",
    "Record family",
    "Record type",
    "Record ID",
    "Record",
    "Exported at",
    "Exported by",
    "History incomplete",
    "Revision",
    "Audit event IDs",
    "Partial entry",
    "Action",
    "Changed by",
    "Changed at",
    "Reason",
    "Field",
    "Previous value",
    "Previous value recorded",
    "New value",
    "New value recorded",
    "Signature ID",
    "Signature kind",
    "Meaning",
    "Signed name",
    "Signed username",
    "Signed roles",
    "Signed at",
    "Signature checksum",
    "Signature verification",
)


def _signature_rows(record_history):
    revision_by_signature = {
        signature.id: entry.number
        for entry in record_history.revisions
        for signature in entry.signatures
    }
    return [
        (
            signature,
            revision_by_signature.get(signature.id),
            " · ".join(filter(None, (KIND_LABELS.get(signature.kind), signature.action))),
        )
        for signature in record_history.signatures
    ]


def _export_blocked(record_history):
    return record_history.missing_signature or any(
        not signature.intact for signature in record_history.signatures
    )


def _family_module_view(view):
    @wraps(view)
    def wrapped(request, family, pk):
        if module := history.owner_module(family):
            return module_view(module)(view)(request, family, pk)
        return view(request, family, pk)

    return wrapped


@transaction.non_atomic_requests
@never_cache
@_family_module_view
@login_required
@require_GET
def detail(request, family, pk):
    # Ticket form reads hold the ticket and current access gate while they verify scope.
    reading = transaction.atomic if family == "ticket-form" else one_reading
    with reading():
        reader = reading_account(request)
        subject, record_history = history.read_subject_history(reader, family, pk)
        menu = menu_reading(request, reader)
    nav_key = None
    try:
        match = resolve(urlsplit(record_history.url).path)
    except Resolver404:
        pass
    else:
        # Use the same sidebar item as the authorized record this page belongs to.
        nav_key = ROUTE_ITEMS.get(match.view_name)
        if family == "agreement" and subject.record.supplier_id:
            nav_key = "suppliers"

    page_title = "Record history"
    revisions = record_history.revisions
    form, comparison = None, None
    if len(revisions) >= 2:
        form = RevisionComparison(request.GET or None, revisions)
        if form.is_valid():
            comparison = record_history.compare(
                form.cleaned_data["earlier"], form.cleaned_data["later"]
            )
    response = render(
        request,
        "core/record_history.html",
        {
            **menu,
            "page_title": page_title,
            "history": record_history,
            "signature_rows": _signature_rows(record_history),
            "nav_item": nav_key,
            "nav_section": ITEMS.get(nav_key),
            "comparison_form": form,
            "comparison": comparison,
            "export_blocked": _export_blocked(record_history),
            "scope_note": TICKET_FORM_SCOPE if family == "ticket-form" else "",
        },
    )
    _note_access(request, family, pk)
    return response


def _note_access(request, family, pk):
    if family == "ticket-form":
        access.note(request, AccessKind.FORM_DETAILS, ticket_id=pk)


def _csv_cell(value):
    """Preserve the original text and prevent spreadsheet formula evaluation."""
    text = "" if value is None else str(value)
    for char in text:
        if char in FORMULA_LEADS:
            return "'" + text
        if not char.isspace():
            break
    return text


def _values(change):
    return {
        "Field": change.field,
        "Previous value": change.before,
        "Previous value recorded": "Yes" if change.before is not None else "No",
        "New value": change.after,
        "New value recorded": "Yes" if change.after is not None else "No",
    }


def _csv_rows(record_history, signature_rows):
    yield {"Row type": "Record"}
    for change in record_history.current:
        yield {"Row type": "Current field", **_values(change)}
    for entry in record_history.entries:
        key = {
            "Revision": entry.number,
            "Audit event IDs": " ".join(entry.event_ids),
        }
        yield {
            "Row type": "Revision" if entry.number is not None else "Earlier event",
            **key,
            "Partial entry": "Yes" if entry.partial else "No",
            "Action": entry.action,
            "Changed by": entry.actor,
            "Changed at": entry.at.isoformat(),
            "Reason": entry.reason,
        }
        for change in entry.changes:
            yield {"Row type": "Field change", **key, **_values(change)}
    for signature, revision, _ in signature_rows:
        yield {
            "Row type": "Signature",
            "Revision": revision,
            "Action": signature.action,
            "Signature ID": signature.id,
            "Signature kind": signature.kind,
            "Meaning": signature.meaning,
            "Signed name": signature.name,
            "Signed username": signature.username,
            "Signed roles": signature.roles,
            "Signed at": signature.at.isoformat(),
            "Signature checksum": signature.checksum,
            "Signature verification": "Verified",
        }


def _write_csv(output, record_history, signature_rows, actor, exported_at):
    metadata = {
        "Record family": record_history.family,
        "Record type": record_history.label,
        "Record ID": record_history.pk,
        "Record": record_history.title,
        "Exported at": exported_at.isoformat(),
        "Exported by": actor.get_username(),
        "History incomplete": "Yes" if record_history.incomplete else "No",
    }
    text = TextIOWrapper(output, encoding="utf-8-sig", newline="")
    try:
        writer = csv.writer(text)
        writer.writerow(CSV_COLUMNS)
        for row in _csv_rows(record_history, signature_rows):
            values = metadata | row
            writer.writerow(_csv_cell(values.get(column)) for column in CSV_COLUMNS)
        text.flush()
    finally:
        text.detach()


def _export(request, family, pk, *, kind):
    output = TemporaryFile()
    try:
        # The adapter checks the current reader and holds its domain locks. Keep those
        # locks until the complete file and its audit event can commit together.
        with transaction.atomic(), holding(request.user) as actor:
            if actor is None or not actor.is_active:
                raise PermissionDenied
            if module := history.owner_module(family):
                lock_enabled(module)
            subject, record_history = history.read_subject_history(actor, family, pk)
            if _export_blocked(record_history):
                messages.error(request, EXPORT_REFUSAL)
                output.close()
                return redirect("record_history:detail", family, pk)
            signatures = _signature_rows(record_history)
            zone = reader_zone(request)
            exported_at = timezone.localtime(timezone.now(), ZoneInfo(zone) if zone else None)
            if kind == "csv":
                _write_csv(output, record_history, signatures, actor, exported_at)
            else:
                report = render_to_string(
                    "core/record_history_print.html",
                    {
                        "history": record_history,
                        "signature_rows": signatures,
                        "exported_at": exported_at,
                        "exported_by": actor.get_full_name() or actor.get_username(),
                        "scope_note": TICKET_FORM_SCOPE if family == "ticket-form" else "",
                    },
                    request=request,
                )
                output.write(report.encode())
            output.seek(0)
            checksum = file_digest(output, "sha256").hexdigest()
            output.seek(0)
            record_event(
                actor=actor,
                obj=subject.record,
                action=EXPORT_ACTION,
                after={
                    "family": family,
                    "format": kind,
                    "sha256": checksum,
                    "history_incomplete": record_history.incomplete,
                    "revision_count": len(record_history.revisions),
                    "signature_count": len(signatures),
                },
            )
        response = FileResponse(
            output,
            as_attachment=kind == "csv",
            filename=f"{family}-{pk}-history.{kind}",
            content_type=f"text/{kind}; charset=utf-8",
        )
        response["Content-Security-Policy"] = (
            "default-src 'none'; base-uri 'none'; form-action 'none';"
            " style-src 'self'; font-src 'self'; img-src 'self'; frame-ancestors 'none'"
        )
        response["X-Content-Type-Options"] = "nosniff"
        response["Cross-Origin-Resource-Policy"] = "same-origin"
        _note_access(request, family, pk)
        return response
    except BaseException:
        output.close()
        raise


@never_cache
@_family_module_view
@login_required
@require_POST
def printable(request, family, pk):
    return _export(request, family, pk, kind="html")


@never_cache
@_family_module_view
@login_required
@require_POST
def csv_download(request, family, pk):
    return _export(request, family, pk, kind="csv")
