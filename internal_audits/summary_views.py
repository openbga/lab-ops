"""The audit summary, for management review: audits against each programme, audits started and
reported by month, the findings of the reports signed by class and by area, and responses past
their date (internal_audits.summary). Every staff role reads it while the module is on
(internal_audits.selectors: 404 while it is off, 403 for an account without a laboratory role);
it changes nothing."""

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core.concurrency import one_reading, reading_account

from . import selectors, services, summary
from .forms import SHOW_OVERDUE
from .views import FINDINGS_TITLE, LIST_TITLE

TITLE = "Audit summary"
# (anchor, label) of the sections after the programmes', in page order.
SECTIONS = (
    ("months-heading", "Audits by month"),
    ("classes-heading", "Findings by class"),
    ("areas-heading", "Findings by area"),
    ("past-heading", "Responses past their date"),
)


def programme_anchor(programme):
    return f"programme-{programme.pk}-heading"


def _toc(counts):
    """The page's sections: one for each programme counted (one for none), then SECTIONS."""
    programmes = [
        (programme_anchor(entry["programme"]), f"Audits against {entry['programme'].number}")
        for entry in counts["programmes"]
    ] or [("programmes-heading", "Audits against the programme")]
    return [*programmes, *SECTIONS]


def _areas_empty(counts):
    """The empty state of Findings by area: no findings at all, or none of an audit planned from a
    programme item."""
    if counts["finding_totals"]["findings"]:
        return {
            "areas_empty_title": "No findings of audits planned from a programme",
            "areas_empty_body": "Findings count under the areas of the programme items their audit "
            "was planned from.",
        }
    return {
        "areas_empty_title": "No findings in the reports of the last twelve months",
        "areas_empty_body": "",
    }


@login_required
@require_safe
@transaction.non_atomic_requests  # one_reading opens its own transaction (ATOMIC_REQUESTS)
def summary_page(request):
    # The laboratory's day is read before the records, so the day the page counts is never later
    # than its reading of them. The reader's account (its name and roles, and so the account menu
    # and the sidebar's links) and every table then come from one reading
    # (core.concurrency.one_reading): the page is rendered inside it. Layout preferences such as
    # the sidebar's state are read as on every page (core.preferences), not by this reading.
    today = services.laboratory_today()
    with one_reading():
        user = reading_account(request)
        counts = summary.counts(
            audits=selectors.staff_audits(user),
            findings=selectors.staff_findings(user),
            programmes=selectors.staff_programmes(user),
            today=today,
        )
        for entry in counts["programmes"]:
            entry["anchor"] = programme_anchor(entry["programme"])
        findings_url = reverse("internal_audits:finding-list")
        response = render(
            request,
            "internal_audits/summary.html",
            {
                "page_title": TITLE,
                "list_title": LIST_TITLE,
                "toc": _toc(counts),
                "counts": counts,
                "states": [
                    (state, summary.coverage.STATE_LABELS[state]) for state in summary.STATES
                ],
                "bands": [(key, label) for key, label, *_rest in summary.PAST_BANDS],
                "findings_title": FINDINGS_TITLE,
                **_areas_empty(counts),
                "overdue_url": f"{findings_url}?show={SHOW_OVERDUE}",
            },
        )
    return response
