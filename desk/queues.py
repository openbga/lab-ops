"""Counts beside ticket queues, read together for the account opening the list."""

from functools import cache, partial

from django import forms
from django.contrib.postgres.fields import ArrayField
from django.db.models import BigIntegerField, Count, Func, Q, Subquery

from core.lists import list_rows
from service_levels.selectors import annotate_clock_state

from .lists import SYSTEM_VIEWS, FilterChoices, RequestFilter, _view_conditions, list_query


class _ChoiceKey(forms.Field):
    """Validate a saved model choice inside the count statement. The list compares a ticket's
    foreign key with the selected object. Here the same field queryset supplies its key, or SQL
    NULL for a choice no longer offered, matching no tickets. No lookup per saved filter."""

    def __init__(self, field):
        super().__init__(required=field.required)
        self.queryset = field.queryset

    def to_python(self, value):
        if value in self.empty_values:
            return None
        key = self.queryset.model._meta.pk.to_python(value)
        return Subquery(self.queryset.filter(pk=key).order_by().values("pk"))


class _CountFilter(RequestFilter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if isinstance(field, forms.ModelChoiceField):
                self.fields[name] = _ChoiceKey(field)


def queue_counts(user, saved_filters, now):
    """System views in picker order, then the saved views. The system conditions share one
    scan. For additional filters count membership in the exact queryset the list would open,
    with repeated combinations counted only once. An array keeps one result column even when
    many distinct views have been shared."""
    query = list_query(user, now, counts_only=True)
    query["form_class"] = partial(_CountFilter, user=user, choices_for=cache(FilterChoices))
    conditions = _view_conditions(user, now)
    counts = [Count("pk", filter=conditions[key] or None) for key in SYSTEM_VIEWS]
    indices = {frozenset({"view": key}.items()): i for i, key in enumerate(SYSTEM_VIEWS)}
    order = list(range(len(counts)))
    for params in saved_filters:
        key = frozenset(params.items())
        if key not in indices:
            rows = list_rows(params, **query)
            indices[key] = len(counts)
            counts.append(Count("pk", filter=Q(pk__in=rows.values("pk"))))
        order.append(indices[key])
    array = Func(
        *counts, template="ARRAY[%(expressions)s]", output_field=ArrayField(BigIntegerField())
    )
    totals = annotate_clock_state(query["queryset"], now).aggregate(totals=array)["totals"]
    return [totals[i] for i in order]
