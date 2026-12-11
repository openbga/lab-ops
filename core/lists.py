"""Server-rendered list pages: one filtered, sorted, paginated grid per call (core.grids)."""

from django.db.models import Q
from django.http import HttpResponseBadRequest, QueryDict
from django.shortcuts import render

from core.grids import GridRequest, active_filters, shown


def return_list_params(request, form_class):
    """Only the list's filters, sorting, and pagination may travel back from a record."""
    params = QueryDict(request.GET.get("list", ""))
    allowed = {*form_class.base_fields, "page", "per_page", "sort"}
    return {key: value for key, value in params.items() if key in allowed}


def narrow(queryset, cleaned, *, search_fields=(), filter_fields=None, date_fields=(), refine=None):
    """`queryset` narrowed by a list's valid filters (`cleaned`, its filter form's cleaned data):
    the search, the plain matches of `filter_fields`, Active, the date ranges of `date_fields` and
    `refine`. What list_response pages, and what a dashboard row counts (list_rows)."""
    if cleaned.get("q"):
        condition = Q()
        for field in search_fields:
            condition |= Q(**{f"{field}__icontains": cleaned["q"]})
        queryset = queryset.filter(condition)
    for param, field in (filter_fields or {}).items():
        if cleaned.get(param):
            queryset = queryset.filter(**{field: cleaned[param]})
    if cleaned.get("active") in {"yes", "no"}:
        queryset = queryset.filter(is_active=cleaned["active"] == "yes")
    for prefix, field in date_fields:
        for suffix, lookup in (("from", "gte"), ("to", "lte")):
            if value := cleaned.get(f"{prefix}_{suffix}"):
                queryset = queryset.filter(**{f"{field}__date__{lookup}": value})
    if refine:
        queryset = refine(queryset, cleaned)
    return queryset


def list_rows(
    params,
    *,
    queryset,
    form_class,
    search_fields=(),
    filter_fields=None,
    date_fields=(),
    refine=None,
):
    """The rows a list shows for the filters in `params` (a dict, or the list address's query),
    before its order and page: the same filter form and the same narrowing (narrow) its page
    runs through list_response, so a dashboard row that counts these counts what the list opened
    with `params` lists. The keyword arguments are the list's own, as its view passes them to
    list_response (each list declares them once, in a `*_query(user)` function). An invalid
    filter gives no rows, as on the page."""
    form = form_class(params)
    if not form.is_valid():
        return queryset.none()
    return narrow(
        queryset,
        form.cleaned_data,
        search_fields=search_fields,
        filter_fields=filter_fields,
        date_fields=date_fields,
        refine=refine,
    )


def toolbar_context(form, chips, *, inline=(), more=(), placeholder=""):
    """Context for includes/grid_toolbar.html: fields by role, whether More filters is open."""
    data = form.data if form.is_bound else {}
    return {
        "inline": [form[name] for name in inline],
        "more": [form[name] for name in more],
        "more_open": bool(form.errors) or any(data.get(name) for name in more),
        "active": bool(chips) or bool(form.errors),
        "placeholder": placeholder,
    }


def list_response(
    request,
    *,
    queryset,
    columns,
    default_sort,
    form_class,
    search_fields,
    filter_fields,
    date_fields=(),
    template,
    title,
    inline=(),
    more=(),
    placeholder="",
    extra=None,
    refine=None,
):
    """Render `template` with one page of `queryset`, filtered by `form_class` from the query
    string. `filter_fields` maps a filter field to the ORM path it must equal; `date_fields` holds
    (prefix, path) pairs for `<prefix>_from` / `<prefix>_to`; `refine(queryset, cleaned_data)`
    applies any filter that is not a plain match. An invalid filter shows no rows, never all."""
    try:
        grid = GridRequest.parse(request.GET, columns, default_sort)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    data = request.GET.copy()
    data["q"] = grid.query
    form = form_class(data)
    if form.is_valid():
        queryset = narrow(
            queryset,
            form.cleaned_data,
            search_fields=search_fields,
            filter_fields=filter_fields,
            date_fields=date_fields,
            refine=refine,
        )
        shown(request, grid)  # applied with valid filters: this page size and sort may be saved
    else:
        queryset = queryset.none()
    chips = active_filters(request, form)
    return render(
        request,
        template,
        {
            "page_title": title,
            "page_obj": grid.page(queryset, columns),
            "filter_form": form,
            "q": grid.query,
            "sort": grid.sort,
            "per_page": grid.per_page,
            "active_filters": chips,
            **toolbar_context(form, chips, inline=inline, more=more, placeholder=placeholder),
            **(extra or {}),
        },
    )
