"""The audit summary, for management review: audits against each programme, audits started and
reported by month, the findings of the reports signed by class and by area, and responses past
their date (internal_audits.summary). Every staff role reads it while the module is on
(internal_audits.selectors: 404 while it is off, 403 for an account without a laboratory role);
it changes nothing."""

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from nonconformance.views import _drawn_in_reading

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


@require_safe
@login_required
@_drawn_in_reading
def summary_page(request):
    # Drawn in one reading with the reader's account (_drawn_in_reading): every table counts the
    # same records at one moment, on one laboratory day.
    user = request.user
    audits = selectors.staff_audits(user)
    findings = selectors.staff_findings(user)
    programmes = selectors.staff_programmes(user)
    counts = summary.counts(
        audits=audits,
        findings=findings,
        programmes=programmes,
        today=services.laboratory_today(),
    )
    for entry in counts["programmes"]:
        entry["anchor"] = programme_anchor(entry["programme"])
    findings_url = reverse("internal_audits:finding-list")
    return render(
        request,
        "internal_audits/summary.html",
        {
            "page_title": TITLE,
            "list_title": LIST_TITLE,
            "toc": _toc(counts),
            "counts": counts,
            "states": [(state, summary.coverage.STATE_LABELS[state]) for state in summary.STATES],
            "bands": [(key, label) for key, label, *_rest in summary.PAST_BANDS],
            "findings_title": FINDINGS_TITLE,
            "overdue_url": f"{findings_url}?show={SHOW_OVERDUE}",
        },
    )
