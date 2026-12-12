"""Private ticket records and an explicit, audited download for one person."""

import csv
import io

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from attachments.downloads import file_response
from core.concurrency import one_reading, reading_account
from core.grids import PAGE_SIZES
from core.ids import whole_number
from core.lists import list_response
from dataimport.importing import FORMULA_STARTS
from desk.models import ServiceRequest

from . import disclosure_selectors as selectors
from .disclosure_forms import AccountingForm, DisclosureFilter, DisclosureForm
from .disclosure_models import Disclosure
from .disclosure_services import export_accounting, record_disclosure
from .selectors import tickets
from .views import _form_error, _reading


def _filter(queryset, data):
    if data["entries"]:
        queryset = queryset.filter(has_disclosures=data["entries"] == "yes")
    if data["linked"]:
        queryset = queryset.filter(has_person=data["linked"] == "yes")
    return queryset


@login_required
@never_cache
@require_safe
@_reading
def disclosures(request):
    return list_response(
        request,
        queryset=selectors.disclosure_log(request.user),
        columns={
            "ticket": "pk",
            "team": "team__name",
            "person": "has_person",
            "count": "disclosure_count",
            "latest": ("-has_disclosures", "latest_disclosure"),
        },
        default_sort="-latest",
        form_class=DisclosureFilter,
        search_fields=("number",),
        filter_fields={},
        inline=("entries", "linked"),
        refine=_filter,
        placeholder="Ticket number",
        title="Disclosure log",
        template="privacy/disclosures/list.html",
    )


def _ticket(actor, ticket_id):
    return get_object_or_404(tickets(actor), pk=ticket_id)


@login_required
@never_cache
@require_safe
@_reading
def ticket(request, ticket_id):
    item = _ticket(request.user, ticket_id)
    history = list(selectors.history(request.user, ticket_id))
    for row in history:
        row.event_title = (
            f"Entry {row.pk} corrects entry {row.replaces_id}"
            if row.replaces_id
            else f"Entry {row.pk} recorded"
        )
    size = whole_number(request.GET.get("per_page"))
    current = sorted(
        (row for row in history if not getattr(row, "replacement", None)),
        key=lambda row: (row.disclosed_on, row.pk),
        reverse=True,
    )
    return render(
        request,
        "privacy/disclosures/ticket.html",
        {
            "page_title": f"Disclosures for {item.number}",
            "ticket": item,
            "person": selectors.current_person(request.user, ticket_id),
            "disclosures": Paginator(current, size if size in PAGE_SIZES else 25).get_page(
                request.GET.get("page")
            ),
            "history": history,
        },
    )


def _draw(request, template, title, ticket, form, **extra):
    # Also check the worker and ticket after a failed write, before redisplaying private data.
    with one_reading():
        if request.method == "POST":
            _ticket(reading_account(request), ticket.pk)
        return render(
            request,
            f"privacy/disclosures/{template}.html",
            {
                "page_title": title,
                "form": form,
                "ticket": ticket,
                "cancel_url": reverse("privacy:disclosure-ticket", args=[ticket.pk]),
                **extra,
            },
        )


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
@_reading
def record(request, ticket_id=None, pk=None):
    previous = None
    if pk is not None:
        previous = get_object_or_404(
            Disclosure.objects.select_related("person", "replacement").filter(
                ticket__in=tickets(request.user)
            ),
            pk=pk,
        )
        ticket_id = previous.ticket_id
    item = _ticket(request.user, ticket_id)
    person = selectors.current_person(request.user, ticket_id)
    form = DisclosureForm(
        request.POST if request.method == "POST" else None,
        ticket=item,
        person=person,
        previous=previous,
    )
    if form.is_valid():
        try:
            record_disclosure(
                actor=request.user, ticket_id=item.pk, replaces_id=pk, **form.cleaned_data
            )
        except ServiceRequest.DoesNotExist as exc:
            raise Http404 from exc
        except ValidationError as exc:
            _form_error(form, exc)
        else:
            messages.success(
                request, "Disclosure corrected." if previous else "Disclosure recorded."
            )
            return redirect("privacy:disclosure-ticket", ticket_id=item.pk)
    title = "Correct disclosure" if previous else "Record disclosure"
    return _draw(request, "form", title, item, form, previous=previous)


def _cell(value):
    text = str(value)
    starts = (*FORMULA_STARTS, "\n")
    return "'" + text if text.startswith(starts) or text.lstrip().startswith(starts) else text


def _download(rows):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        [
            "Date disclosed",
            "Recipient",
            "Recipient address",
            "Information disclosed",
            "Purpose",
            "Request reference",
        ]
    )
    writer.writerows([_cell(value) for value in row] for row in rows)
    data = output.getvalue().encode("utf-8-sig")
    return file_response(
        data,
        content_type="text/csv; charset=utf-8",
        size=len(data),
        filename="accounting-of-disclosures.csv",
    )


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
@_reading
def accounting(request, ticket_id):
    item = _ticket(request.user, ticket_id)
    person = selectors.current_person(request.user, ticket_id)
    if not person:
        raise Http404
    form = AccountingForm(
        request.POST if request.method == "POST" else None,
        initial={
            "expected_revision": item.revision,
            "person_id": person.pk,
            "link_revision": person.link.revision,
        },
    )
    if form.is_valid():
        try:
            rows = export_accounting(actor=request.user, ticket_id=item.pk, **form.cleaned_data)
        except ServiceRequest.DoesNotExist as exc:
            raise Http404 from exc
        except ValidationError as exc:
            _form_error(form, exc)
        else:
            return _download(rows)
    return _draw(request, "accounting", "Accounting of disclosures", item, form, person=person)
