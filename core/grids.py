"""Server pagination/sort and filter links for progressively enhanced HTML tables."""

from dataclasses import dataclass

from django import forms
from django.core.paginator import Paginator
from django.db.models.query import EmptyQuerySet

PAGE_SIZES = (25, 50, 100)


class PageSizeForm(forms.Form):
    """The rows-per-page control of includes/pagination.html; GridRequest.parse checks the value."""

    per_page = forms.TypedChoiceField(
        label="Rows per page", choices=[(size, str(size)) for size in PAGE_SIZES], coerce=int
    )


@dataclass(frozen=True)
class GridRequest:
    page_number: str
    per_page: int
    sort: str
    query: str

    @classmethod
    def parse(cls, params, columns, default_sort):
        try:
            per_page = int(params.get("per_page") or 25)  # an empty value means the default
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid page size. Choose 25, 50 or 100.") from exc
        if per_page not in PAGE_SIZES:
            raise ValueError("Invalid page size. Choose 25, 50 or 100.")
        sort = params.get("sort") or default_sort
        if sort.removeprefix("-") not in columns:
            sort = default_sort
        return cls(params.get("page", "1"), per_page, sort, params.get("q", "").strip())

    def ordered(self, queryset, columns):
        """A column can give (*groups, field) to keep groups in the same order in both
        directions. Within each group, sort by the field and break ties by primary key."""
        # Invalid filters skip refinement, so an empty list can lack sort annotations.
        if isinstance(queryset, EmptyQuerySet):
            return queryset.order_by("pk")
        field = columns[self.sort.removeprefix("-")]
        groups = []
        if isinstance(field, tuple):
            *groups, field = field
        return queryset.order_by(*groups, ("-" if self.sort.startswith("-") else "") + field, "pk")

    def page(self, queryset, columns):
        return Paginator(self.ordered(queryset, columns), self.per_page).get_page(self.page_number)


def chosen_query(request):
    """The request's query parameters without those the list middleware added from the person's
    saved settings (request.vr_saved_params, core.preferences): what a list's links, forms and
    record links carry, so they re-send only what the person chose and never save again a value
    another tab has changed since."""
    query = request.GET.copy()
    for name in getattr(request, "vr_saved_params", ()):
        query.pop(name, None)
    return query


def shown(request, grid):
    """Note on `request` the page size and sort its list applies, once its filters are valid (with
    or without matching rows): the list middleware (core.preferences.GridPreferenceMiddleware)
    saves those the address gave, and only those, when the response succeeds."""
    request.vr_grid = grid
    return grid


def active_filters(request, form):
    """Build removable links from validated, named filters without a query DSL."""
    chips = []
    for name, value in form.cleaned_data.items():
        if name in {"sort", "page", "per_page", "saved"} or value in (None, "", "all", [], ()):
            continue
        field = form.fields[name]
        label = field.label or name.replace("_", " ").capitalize()
        display = value
        if hasattr(field, "choices") and not hasattr(field, "queryset"):
            display = dict(field.choices).get(value, value)
        params = request.GET.copy()
        params.pop(name, None)
        params.pop("page", None)
        for saved in getattr(request, "vr_saved_params", ()):
            params.pop(saved, None)  # added from the user's saved settings; re-added on arrival
        chips.append(
            {
                "name": name,
                "label": label,
                "value": str(display),
                "remove_url": "?" + params.urlencode(),
            }
        )
    return chips
