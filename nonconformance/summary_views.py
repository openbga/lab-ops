"""The quality summary: nonconformances raised per month by source and by area, and CAPAs opened
and closed, their time to close, effectiveness checks, actions by the month they fall due and
requests for more time, over the last twelve months (summary, capa_summary). Every staff role
reads it while the module is on (selectors, capa_selectors)."""

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from core.concurrency import one_reading

from . import capa_selectors, capa_summary, selectors, summary

# (anchor, label) of the page's sections, in page order.
SECTIONS = (
    ("laboratories-heading", "By performing laboratory"),
    ("months-heading", "Nonconformances by month and source"),
    ("areas-heading", "Nonconformances by area"),
    ("capa-months-heading", "CAPAs by month"),
    ("capa-sources-heading", "CAPAs by what they were opened for"),
    ("capa-areas-heading", "CAPAs by area"),
    ("capa-actions-heading", "CAPA actions by month due"),
    ("capa-extensions-heading", "Requests for more time by month asked"),
)


@transaction.non_atomic_requests  # one_reading opens its own transaction (ATOMIC_REQUESTS)
@login_required
def summary_page(request):
    # Both summaries from one reading and one day, so they count the same months at one moment.
    today = timezone.localdate()
    with one_reading():
        counts = summary.counts(selectors.staff_nonconformances(request.user), today=today)
        capas = capa_summary.counts(capa_selectors.staff_capas(request.user), today=today)
        laboratories = summary.laboratory_rows(counts, capas)
    return render(
        request,
        "nonconformance/summary.html",
        {
            "page_title": "Quality summary",
            "toc": SECTIONS,
            "laboratories": laboratories,
            "counts": counts,
            # (source value, label, twelve-month count) for the totals row and its links.
            "source_totals": [
                (value, label, n)
                for (value, label), n in zip(
                    counts["sources"], counts["source_totals"], strict=True
                )
            ],
            "list_url": reverse("nonconformance:list"),
            "capas": capas,
            "capa_list_url": reverse("nonconformance:capa-list"),
        },
    )
