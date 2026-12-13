from dataclasses import dataclass
from datetime import date, timedelta

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.paginator import Page, Paginator
from django.db import transaction
from django.http import Http404
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST, require_safe

from accounts.directory import is_unrestricted_admin
from core.concurrency import one_reading, reading_account

from .approval_reporting import ApprovalReports
from .exports import csv_download
from .report_forms import ReportMonthForm, month_key
from .reporting import PAGE_SIZE, DeskReports, Month, problem_reasons

MONTH_HEADING = ("reporting-month", "Reporting month")
DESK_SECTIONS = (
    (
        "tickets-opened",
        "Tickets opened",
        ("tickets-team", "tickets-category", "tickets-client", "tickets-channel"),
    ),
    ("client-service", "Service by client", ("client-service",)),
    ("problem-reasons", "Problem reasons", ("problem-reasons",)),
    ("service-performance", "Service performance", ("targets", "elapsed")),
    ("service-ratings", "Service ratings", ("service-ratings",)),
    ("complaints", "Complaints", ("complaints",)),
    (
        "time-worked",
        "Time worked",
        ("work-person", "work-team", "work-category", "work-client"),
    ),
)


@dataclass(frozen=True)
class ReportPage:
    title: str
    route: str
    export_route: str


DESK_PAGE = ReportPage("Desk reports", "desk:reports", "desk:report-export")
APPROVAL_PAGE = ReportPage(
    "Request and approval counts", "desk:approval-reports", "desk:approval-report-export"
)
GROUP_NOUNS = {
    "reasons": "groups",
    "team": "teams",
    "category": "categories",
    "client": "client organizations",
    "service": "client organizations",
    "channel": "channels",
    "person": "people",
}
APPROVAL_GROUP_NOUNS = {
    "requests-form": "ticket forms",
    "approval-steps": "steps",
    "approval-client": "form and client groups",
    "approval-tasks": "form and team groups",
    "approval-totals": "totals",
}
TEXT_COLUMNS = {
    "approval-steps": 2,
    "approval-client": 2,
    "approval-tasks": 2,
    "approval-totals": 4,
}


def _page_numbers(params, slugs):
    pages = {}
    for slug in slugs:
        raw = params.get(f"page-{slug}", "")
        if len(raw) <= 9 and raw.isascii() and raw.isdecimal() and (number := int(raw)) >= 1:
            pages[slug] = number
    return pages


def _panel(table):
    page = (
        Page(table.rows, table.page, Paginator(range(table.group_count), PAGE_SIZE))
        if table.group_count > PAGE_SIZE
        else None
    )
    return {
        "table": table,
        "heading_id": f"report-{table.slug}-heading",
        "page_obj": page,
        "noun": APPROVAL_GROUP_NOUNS.get(table.slug)
        or GROUP_NOUNS.get(table.slug.rsplit("-", 1)[-1]),
        "page_parameter": f"page-{table.slug}",
        "text_columns": len(table.headers) - 1
        if table.slug == "problem-reasons"
        else TEXT_COLUMNS.get(table.slug, 1),
        "compact_columns": table.slug in {"approval-steps", "client-service"},
        "duration_columns": table.slug in {"approval-steps", "elapsed"},
    }


def _selected_month(request, today):
    form = ReportMonthForm(request.GET if "month" in request.GET else None, today=today)
    if form.is_bound and not form.is_valid():
        return form, None
    month = form.cleaned_data["month"] if form.is_bound else form.current
    if not form.is_bound:
        # Carry the displayed month through table pagination even across a month boundary.
        request.GET = request.GET.copy()
        request.GET["month"] = month_key(month)
    return form, Month.through(month, today)


def client_problem_panel(request, client, tickets):
    """The staff directory's ordinary reading of this client's tickets, without export."""
    today = timezone.localdate(timezone.now(), timezone.get_default_timezone())
    form, period = _selected_month(request, today)
    if "list" in request.GET:
        form.fields["list"] = forms.CharField(
            required=False, widget=forms.HiddenInput, initial=request.GET["list"]
        )
    context = {"form": form, "period": period, "report_zone": timezone.get_default_timezone_name()}
    if period:
        page = _page_numbers(request.GET, ("problem-reasons",)).get("problem-reasons", 1)
        context.update(_panel(problem_reasons(tickets, period, page, client=client)))
    return context


def _render(request, reader, form, page, period=None, tables=(), *, status=200):
    context = {
        "page_title": page.title,
        "report_page": page,
        "related_page": APPROVAL_PAGE if page == DESK_PAGE else DESK_PAGE,
        "form": form,
        "period": period,
        "lead_only": reader.lead_only,
        "manage_ratings": page == DESK_PAGE and is_unrestricted_admin(request.user),
        "report_zone": timezone.get_default_timezone_name(),
        "counted_at": reader.now,
    }
    if period:
        panels = {table.slug: _panel(table) for table in tables}
        sections = (
            DESK_SECTIONS
            if page == DESK_PAGE
            else tuple((table.slug, table.title, (table.slug,)) for table in tables)
        )
        context.update(
            month_key=month_key(period.start),
            previous_month=month_key(period.start - timedelta(days=1))
            if period.start > date.min
            else None,
            next_month=month_key(period.end + timedelta(days=1)) if not period.current else None,
            toc=(MONTH_HEADING, *((anchor, title) for anchor, title, _ in sections)),
            sections=[
                (anchor, title, [panels[slug] for slug in slugs])
                for anchor, title, slugs in sections
            ],
        )
    return render(request, "desk/reports/index.html", context, status=status)


@transaction.non_atomic_requests
@never_cache
@login_required
@require_safe
def reports(request):
    return _reports(request, DeskReports, DESK_PAGE)


@transaction.non_atomic_requests
@never_cache
@login_required
@require_safe
def approval_reports(request):
    return _reports(request, ApprovalReports, APPROVAL_PAGE)


def _reports(request, report_reader, page):
    with one_reading():
        actor = reading_account(request)
        reader = report_reader(actor, now=timezone.now())
        form, period = _selected_month(request, reader.today)
        if not period:
            return _render(request, reader, form, page)
        return _render(
            request,
            reader,
            form,
            page,
            period,
            reader.tables(period, pages=_page_numbers(request.GET, reader.slugs)),
        )


@transaction.non_atomic_requests
@never_cache
@login_required
@require_POST
@csrf_protect
def report_export(request, report):
    return _report_export(request, report, DeskReports, DESK_PAGE)


@transaction.non_atomic_requests
@never_cache
@login_required
@require_POST
@csrf_protect
def approval_report_export(request, report):
    return _report_export(request, report, ApprovalReports, APPROVAL_PAGE)


def _report_export(request, report, report_reader, page):
    with one_reading():
        actor = reading_account(request)
        reader = report_reader(actor, now=timezone.now())
        if report not in reader.slugs:
            raise Http404("No such report.")
        form = ReportMonthForm(request.POST, today=reader.today)
        if request.GET or request.POST.keys() - {"month", "csrfmiddlewaretoken"}:
            form.add_error(None, "Choose the month on this page and download the report again.")
        if not form.is_valid():
            return _render(request, reader, form, page, status=400)
        period = reader.month(form.cleaned_data["month"])
        table = reader.export(period, report)
        return csv_download(
            actor=actor,
            report=report,
            month=month_key(period.start),
            columns=table.headers,
            rows=table.rows,
        )
