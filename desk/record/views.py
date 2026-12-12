"""Choose the scope and format of one staff ticket record."""

from tempfile import TemporaryFile

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import FileResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.roles import has_capability
from core import access, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.models import AccessKind
from desk import views
from desk.forms import RevisionForm
from desk.permissions import is_supervisor
from desk.selectors import staff_requests
from jobs.actor import is_system_account

from .errors import ConfirmationRequired, ExportUnavailable
from .service import export_record

TITLE = "Export ticket"


class ExportForm(RevisionForm):
    include_patient = forms.BooleanField(
        required=False,
        label="Include patient information",
        help_text="Add current patient-marked answers and full keys for active person-level links.",
        widget=forms.CheckboxInput(attrs={"autocomplete": "off", "data-vr-clear-choice": True}),
    )


def _page(request, pk, error=None):
    with one_reading():
        actor = reading_account(request)
        if is_system_account(actor):
            raise PermissionDenied
        ticket = get_object_or_404(staff_requests(actor), pk=pk)
        form = ExportForm(initial={"expected_revision": ticket.revision})
        if not has_capability(actor, "view_patient_information"):
            del form.fields["include_patient"]
        queue = views._back(request)
        record = views._record_url(ticket, queue)
        response = render(
            request,
            "desk/record/export.html",
            {
                "page_title": TITLE,
                "crumbs": [
                    ("Tickets", views._queue_url(queue)),
                    (ticket.number, record),
                    (TITLE, None),
                ],
                "ticket": ticket,
                "cancel_url": record,
                "form": form,
                "is_supervisor": is_supervisor(actor),
                "error": error,
            },
        )
        access.note(request, AccessKind.TICKET, ticket_id=pk)
        return response


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def request_export(request, pk):
    if request.method != "POST":
        return _page(request, pk)

    formats = request.POST.getlist("format")
    patient = request.POST.getlist("include_patient")
    revisions = request.POST.getlist("expected_revision")
    revision = whole_number(revisions[0]) if len(revisions) == 1 else None
    if formats not in (["html"], ["zip"]) or patient not in ([], ["on"]) or not revision:
        return _page(request, pk, "Check the export options and choose a format again.")

    archive = formats == ["zip"]
    output = TemporaryFile()
    try:
        number = export_record(
            request,
            pk,
            output,
            archive=archive,
            include_patient=bool(patient),
            expected_revision=revision,
        )
        response = FileResponse(
            output,
            as_attachment=archive,
            filename=f"{number}.{formats[0]}",
            content_type="application/zip" if archive else "text/html; charset=utf-8",
        )
        response["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'self'; base-uri 'none';"
            " form-action 'none'; frame-ancestors 'none'"
        )
        response["X-Content-Type-Options"] = "nosniff"
        response["Cross-Origin-Resource-Policy"] = "same-origin"
        return response
    except ConfirmationRequired:
        output.close()
        return reveal_confirmation_views.ask(request)
    except ExportUnavailable as exc:
        output.close()
        return _page(request, pk, str(exc))
    except BaseException:
        output.close()
        raise
