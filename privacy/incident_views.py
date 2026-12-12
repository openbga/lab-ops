"""Restricted records. Incident text never travels in redirects or general history."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from core.audit import record_event
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lists import list_response
from desk.models import ServiceRequest
from desk.selectors import staff_requests

from . import incident_selectors as selectors
from .incident_forms import IncidentFilter, IncidentForm
from .incident_models import Incident
from .incident_services import record_incident

LIST = "Incidents"


def _filter(rows, filters):
    if term := filters.get("q"):
        pk = whole_number(term.upper().removeprefix("INC-"))
        rows = rows.filter(Q(incident_id=pk) | Q(incident__ticket__number__iexact=term))
    if year := filters.get("year"):
        rows = rows.filter(discovered_on__year=year)
    return rows


@login_required
@require_safe
def incident_list(request):
    with one_reading():
        user = reading_account(request)
        return list_response(
            request,
            queryset=selectors.latest(user).only(
                "incident__ticket__number",
                "discovered_on",
                "assessed_at",
                "individuals_on",
                "secretary_on",
                "media_on",
            ),
            form_class=IncidentFilter,
            columns={
                "number": "incident_id",
                "discovery": "discovered_on",
                "ticket": "incident__ticket__number",
                "assessment": "assessed_at",
                "individuals": "individuals_on",
                "secretary": "secretary_on",
                "media": "media_on",
            },
            default_sort="-discovery",
            title=LIST,
            template="privacy/incidents/list.html",
            search_fields=(),
            filter_fields={},
            refine=_filter,
            inline=("year",),
            placeholder="Incident or ticket number",
        )


def _opened(user, row):
    record_event(
        actor=user,
        action="privacy.incident_opened",
        obj=row.incident,
        after={"revision": row.revision},
    )


@login_required
@require_safe
def incident_detail(request, pk):
    with one_reading():
        user = reading_account(request)
        history = list(selectors.history(user, pk))
        if not history:
            raise Http404
        row = history[-1]
        if "revision" in request.GET:
            revision = whole_number(request.GET["revision"])
            if not revision or revision > len(history):
                raise Http404
            row = history[revision - 1]
        response = render(
            request,
            "privacy/incidents/detail.html",
            {
                "page_title": row.incident.number,
                "row": row,
                "current": row == history[-1],
                "history": history,
                "quality": selectors.quality_record(user, row),
                "records": row.records.select_related(
                    "system", "attachment__link__system"
                ).order_by("pk"),
                "toc": (
                    ("discovery-heading", "Discovery"),
                    ("response-heading", "Response"),
                    ("assessment-heading", "Breach assessment"),
                    ("notice-heading", "Notices"),
                    ("history-heading", "History"),
                ),
            },
        )
        _opened(user, row)
        return response


def _context(user, pk, request):
    if pk is not None:
        previous = get_object_or_404(selectors.latest(user), incident_id=pk)
        return previous.incident.ticket, previous
    if "ticket" in request.GET:
        ticket = get_object_or_404(staff_requests(user), pk=whole_number(request.GET["ticket"]))
        return ticket, None
    return None, None


def _submit(user, form, ticket, previous):
    data = form.cleaned_data
    if data.get("number"):
        ticket = staff_requests(user).filter(number__iexact=data["number"]).first()
        if not ticket:
            raise ValidationError({"number": "Enter the number of a ticket you can open."})
    if "quality" in form.data and "quality" not in form.fields:
        raise ValidationError("Corrective work is unavailable. Reload before saving.")
    return record_incident(
        actor=user,
        details=data,
        ticket_id=ticket.pk if ticket else None,
        ticket_revision=data.get("ticket_revision"),
        incident_id=previous.incident_id if previous else None,
        expected_revision=data.get("expected_revision", 0),
        reason=data.get("reason", ""),
        system_ids=[s.pk for s in data["systems"]],
        attachment_ids=[a.pk for a in data.get("attachments", ())],
        quality=data.get("quality") if "quality" in form.data else None,
    )


@login_required
@require_http_methods(["GET", "POST"])
def incident_form(request, pk=None):
    # The lock and recheck in record_incident need READ COMMITTED.
    with transaction.atomic() if request.method == "POST" else one_reading():
        user = selectors.supervisor(reading_account(request))
        ticket, previous = _context(user, pk, request)
        form = IncidentForm(
            request.POST if request.method == "POST" else None,
            user=user,
            ticket=ticket,
            previous=previous,
        )
        if form.is_valid():
            try:
                row = _submit(user, form, ticket, previous)
            except ValidationError as exc:
                form.add_error(None, exc)
            except (ServiceRequest.DoesNotExist, Incident.DoesNotExist) as exc:
                raise Http404 from exc
            else:
                messages.success(request, "Incident saved.")
                return redirect("privacy:incident-detail", pk=row.incident_id)
        title = "Correct incident" if previous else "New incident"
        cancel = reverse("privacy:incident-list")
        crumbs = [(LIST, cancel)]
        if previous:
            cancel = reverse("privacy:incident-detail", args=[pk])
            crumbs.append((previous.incident.number, cancel))
            _opened(user, previous)
        elif ticket:
            cancel = reverse("desk:request-detail", args=[ticket.pk])
        return render(
            request,
            "privacy/incidents/form.html",
            {
                "page_title": title,
                "form": form,
                "ticket": ticket,
                "submit_label": title if previous else "Create incident",
                "crumbs": [*crumbs, (title, "")],
                "cancel_url": cancel,
            },
        )
