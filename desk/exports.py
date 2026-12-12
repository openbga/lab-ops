"""Private, attributed CSV downloads for the desk. Build the whole file in the same
database reading as the access checks. Only the completed file goes to the HTTP stream."""

import csv
from decimal import Decimal
from hashlib import file_digest
from io import TextIOWrapper
from tempfile import TemporaryFile

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import FileResponse, HttpResponseBadRequest
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from accounts.roles import require_staff
from core.audit import record_event
from core.concurrency import one_reading, reading_account
from dataimport.importing import FORMULA_STARTS
from jobs.actor import is_system_account
from taxonomy.choices import Priority

from . import saved_views
from .lists import SAVED_FILTERS, SYSTEM_VIEWS, validated_queue
from .models import Channel, Status

FORMULA_LEADS = (*FORMULA_STARTS, "\n")


def _cell(value):
    # Only calculated, typed numbers can bypass the text guard. Keep negative totals numeric.
    if isinstance(value, Decimal) and value.is_finite():
        return format(value, "f")
    text = "" if value is None else str(value)
    for char in text:
        if char in FORMULA_LEADS:
            return "'" + text
        if not char.isspace() and char != "\ufeff":
            break
    return text


def csv_download(*, actor, report, columns, rows, month=None):
    """Call inside one_reading after authorizing the current account and report. Only
    server-defined report slugs and normalized months belong in audit events and names."""
    output = TemporaryFile()
    try:
        text = TextIOWrapper(output, encoding="utf-8-sig", newline="")
        try:
            writer = csv.writer(text)
            writer.writerow(map(_cell, columns))
            count = 0
            for row in rows:
                writer.writerow(map(_cell, row))
                count += 1
        finally:
            text.detach()  # flush without closing the file that FileResponse will own
        output.seek(0)
        checksum = file_digest(output, "sha256").hexdigest()
        output.seek(0)
        facts = {"report": report, "format": "csv", "row_count": count, "sha256": checksum}
        if month:
            facts["month"] = month
        # A list or report spans many tickets. Attribute the copy to the exporting
        # account without recording individual rows, searches or saved view names.
        record_event(
            actor=actor,
            obj=actor,
            action="desk.report_exported" if month else "desk.tickets_exported",
            after=facts,
        )
        response = FileResponse(
            output,
            as_attachment=True,
            filename=f"desk-{report}{'-' + month if month else ''}.csv",
            content_type="text/csv; charset=utf-8",
        )
        response["X-Content-Type-Options"] = "nosniff"
        response["Cross-Origin-Resource-Policy"] = "same-origin"
        return response
    except BaseException:
        output.close()
        raise


QUEUE_SALT = "desk.ticket-export"
QUEUE_FIELDS = {*SAVED_FILTERS, "saved", "sort"}
TICKET_COLUMNS = (
    "Number",
    "Opened",
    "Updated",
    "Status",
    "Priority",
    "Team",
    "Region",
    "Performing laboratory",
    "Category",
    "Client organization",
    "Channel",
    "Minutes worked",
)


def queue_token(params, user, view, sort, saved):
    """Carry the exact filters and order shown, including inherited sorts. A missing
    or truncated field must never silently turn a narrow queue into an all-ticket export."""
    if params.get("saved") and saved is None:
        return None
    if saved and (
        not isinstance(saved.filters, dict)
        or set(saved.filters).difference(SAVED_FILTERS)
        or str(saved.filters.get("view", "all")) not in SYSTEM_VIEWS
    ):
        return None
    if params.keys() - QUEUE_FIELDS - {"page", "per_page"} or any(
        len(values) != 1 for _, values in params.lists()
    ):
        return None
    filters = {key: value for key, value in params.items() if key in QUEUE_FIELDS and value}
    filters.update(view=view, sort=sort)
    return signing.dumps((user.pk, filters, saved.revision if saved else None), salt=QUEUE_SALT)


def _export_queue(request, actor):
    if request.GET or request.POST.keys() - {"csrfmiddlewaretoken", "queue"}:
        return None
    tokens = request.POST.getlist("queue")
    if len(tokens) != 1:
        return None
    try:
        account, params, revision = signing.loads(tokens[0], salt=QUEUE_SALT)
    except signing.BadSignature:
        return None
    if account != actor.pk or params.keys() - QUEUE_FIELDS:
        return None
    if saved := params.get("saved"):
        if not saved_views.visible_views(actor).filter(pk=saved, revision=revision).exists():
            return None
    return validated_queue(actor, params)


def _ticket_rows(tickets):
    zone = timezone.get_default_timezone()
    rows = tickets.values(
        "number",
        "created_at",
        "updated_at",
        "status",
        "priority",
        "team__name",
        "region__name",
        "laboratory__name",
        "category__name",
        "client__name",
        "channel",
        "worked_minutes",
    )
    for row in rows.iterator():
        yield (
            row["number"],
            timezone.localtime(row["created_at"], zone).isoformat(),
            timezone.localtime(row["updated_at"], zone).isoformat(),
            Status(row["status"]).label,
            Priority(row["priority"]).label,
            row["team__name"],
            row["region__name"],
            row["laboratory__name"],
            row["category__name"],
            row["client__name"],
            Channel(row["channel"]).label,
            row["worked_minutes"],
        )


@transaction.non_atomic_requests
@never_cache
@login_required
@require_POST
@csrf_protect
@sensitive_post_parameters("queue")
def ticket_export(request):
    with one_reading():
        actor = reading_account(request)
        require_staff(actor)
        if is_system_account(actor):
            raise PermissionDenied
        tickets = _export_queue(request, actor)
        if tickets is None:
            return HttpResponseBadRequest(
                "This ticket view is no longer available for export. "
                "Return to Tickets and reload the list to check its filters."
            )
        return csv_download(
            actor=actor, report="tickets", columns=TICKET_COLUMNS, rows=_ticket_rows(tickets)
        )
