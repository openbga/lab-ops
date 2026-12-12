"""Client instructions. The download address identifies a document, never a version."""

from django.core.paginator import Paginator
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import render
from django.views.decorators.http import require_GET

from attachments.downloads import file_response
from clients.portal import client_required
from core.concurrency import one_reading
from core.forms import SearchFilter
from core.grids import GridRequest, active_filters, shown
from core.lists import toolbar_context
from core.modules import module_view

from . import client_instructions, services
from .models import Version

COLUMNS = {"number": "number", "title": "title", "version": "label", "effective": "effective_from"}


@module_view(services.MODULE)
@client_required
@require_GET
def instructions(request):
    with one_reading():
        rows = client_instructions.library(request)
        try:
            grid = GridRequest.parse(request.GET, COLUMNS, "number")
        except ValueError as exc:
            return HttpResponseBadRequest(str(exc))
        form = SearchFilter({"q": grid.query})
        # The approved title belongs to the verified signature. Apply the grid to those
        # public rows only, including its counts and ordering.
        if form.is_valid():
            shown(request, grid)
            query = form.cleaned_data["q"].casefold()
            if query:
                rows = [
                    row
                    for row in rows
                    if query in row.number.casefold() or query in row.title.casefold()
                ]
            field = COLUMNS[grid.sort.removeprefix("-")]
            rows.sort(key=lambda row: getattr(row, field), reverse=grid.sort.startswith("-"))
        else:
            rows = []
        chips = active_filters(request, form)
        return render(
            request,
            "documents/instructions.html",
            {
                "page_title": "Instructions",
                "page_obj": Paginator(rows, grid.per_page).get_page(grid.page_number),
                "filter_form": form,
                "q": grid.query,
                "sort": grid.sort,
                "per_page": grid.per_page,
                "active_filters": chips,
                **toolbar_context(form, chips, placeholder="Number or title"),
            },
        )


@module_view(services.MODULE)
@client_required
@require_GET
def instruction_file(request, pk):
    with one_reading():
        try:
            version, data = client_instructions.current_file(request, pk)
        except Version.DoesNotExist as exc:
            raise Http404 from exc
    return file_response(
        data, content_type=version.content_type, size=version.size, filename=version.download_name
    )
