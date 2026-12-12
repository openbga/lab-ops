"""Work private records in ordinary ticket scope, and configure privacy lists as an admin."""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, CharField, OuterRef, Subquery, Value, When
from django.db.models.functions import Coalesce, Substr
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lists import list_response
from desk.models import ServiceRequest

from . import selectors, services
from .forms import (
    CorrectForm,
    DecisionForm,
    ExtendForm,
    MethodActiveForm,
    MethodForm,
    NotifyForm,
    PeriodForm,
    RegisterForm,
    RequestFilter,
    RequestStage,
    VerificationForm,
)
from .models import PrivacyRequest, RequestKind
from .permissions import request_kind, require_admin

LIST_TITLE = "Privacy requests"
SETTINGS_TITLE = "Privacy settings"
CHECKS_TITLE = "Identity and authority checks"


def _reading(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.method == "POST":
            return view(request, *args, **kwargs)
        with one_reading():
            reading_account(request)
            return view(request, *args, **kwargs)

    return transaction.non_atomic_requests(wrapped)


def _ticket(actor, pk):
    return get_object_or_404(selectors.tickets(actor).select_related("category__parent"), pk=pk)


def _detail_url(pk):
    return reverse("privacy:request-detail", args=[pk])


def _ticket_url(ticket, contact=None):
    detail = reverse("desk:request-detail", args=[ticket.pk])
    return detail + f"#contact-{contact.pk}" if contact else detail


def _period(user, kind):
    return selectors.periods(user).filter(kind=kind).first()


@login_required
@require_safe
@_reading
def request_list(request):
    current = PrivacyRequest.objects.filter(ticket_id=OuterRef("pk")).order_by("-revision")
    tickets = selectors.request_tickets(request.user).annotate(
        request_type=Coalesce(Subquery(current.values("kind")[:1]), Substr("category__key", 9)),
        request_due=Subquery(current.values("due_on")[:1]),
        request_received=Subquery(current.values("received_on")[:1]),
        request_notified=Subquery(current.values("notified_on")[:1]),
        request_decided=Subquery(current.values("decided_at")[:1]),
    )
    tickets = tickets.annotate(
        request_stage=Case(
            When(request_received__isnull=True, then=Value(RequestStage.UNREGISTERED)),
            When(request_notified__isnull=False, then=Value(RequestStage.NOTIFIED)),
            When(request_decided__isnull=False, then=Value(RequestStage.DECIDED)),
            default=Value(RequestStage.OPEN),
            output_field=CharField(),
        ),
        work_order=Case(
            When(request_received__isnull=True, then=Value(0)),
            When(request_notified__isnull=False, then=Value(2)),
            default=Value(1),
        ),
    )
    return list_response(
        request,
        queryset=tickets,
        columns={
            "ticket": "number",
            "type": "request_type",
            "due": ("work_order", "request_due"),
            "received": "request_received",
            "stage": "request_stage",
        },
        default_sort="due",
        form_class=RequestFilter,
        search_fields=("number",),
        filter_fields={"kind": "request_type", "stage": "request_stage"},
        template="privacy/request_list.html",
        title=LIST_TITLE,
        inline=("kind", "stage"),
        placeholder="Ticket number",
        extra={"request_types": RequestKind.choices},
    )


def _stage(record):
    if record is None:
        return RequestStage.UNREGISTERED
    if record.notified_on:
        return RequestStage.NOTIFIED
    if record.decision:
        return RequestStage.DECIDED
    return RequestStage.OPEN


HISTORY_FIELDS = {
    "received_on": "Date received",
    "days": "Response period",
    "due_on": "Due date",
    "extended_to": "Revised due date",
    "extension_reason": "Reason for extension",
    "decision": "Decision",
    "notified_on": "Date person notified",
}


def _history(records):
    before = None
    for row in reversed(records):
        changes = []
        for field, label in HISTORY_FIELDS.items():
            prior = getattr(before, field, None)
            value = getattr(row, field)
            if prior != value and (prior or value):
                changes.append((label, prior, value))
        yield {"row": row, "changes": changes}
        before = row


@login_required
@require_safe
@_reading
def request_detail(request, pk):
    actor = request.user
    ticket = _ticket(actor, pk)
    history = list(selectors.history(actor, pk))
    record = history[0] if history else None
    kind = record.kind if record else request_kind(ticket)
    period = _period(actor, kind) if kind and not record else None
    checks = Paginator(selectors.verifications(actor, pk), 25).get_page(
        request.GET.get("checks_page")
    )
    next_title, next_url = {
        RequestStage.UNREGISTERED: (
            "Register privacy request",
            reverse("privacy:request-register", args=[pk]) if period else "",
        ),
        RequestStage.OPEN: ("Record decision", reverse("privacy:request-decide", args=[pk])),
        RequestStage.DECIDED: (
            "Record notification",
            reverse("privacy:request-notify", args=[pk]),
        ),
        RequestStage.NOTIFIED: ("", ""),
    }[_stage(record)]
    title = f"Privacy request {ticket.number}" if kind else CHECKS_TITLE
    crumbs = [(LIST_TITLE, reverse("privacy:request-list"))] if kind else []
    crumbs.extend([(ticket.number, _ticket_url(ticket)), (title, None)])
    return render(
        request,
        "privacy/request_detail.html",
        {
            "page_title": title,
            "ticket": ticket,
            "record": record,
            "kind": RequestKind(kind).label if kind else "",
            "stage": _stage(record),
            "period": period,
            "checks": checks,
            "history": list(_history(history)),
            "next_title": next_title,
            "next_url": next_url,
            "crumbs": crumbs,
            "toc": [
                *([("request-details", "Request details")] if kind else []),
                ("checks", CHECKS_TITLE),
                *([("request-history", "History")] if history else []),
            ],
        },
    )


def _form_error(form, error):
    if hasattr(error, "error_dict"):
        for name, errors in error.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, error)


def _action_form(
    request,
    form,
    *,
    title,
    apply,
    success,
    ticket=None,
    contact=None,
    cancel_url=None,
    next_url=None,
    note="",
    unavailable="",
    destructive=False,
):
    if ticket:
        cancel_url = cancel_url or _detail_url(ticket.pk)
        crumbs = [
            (ticket.number, _ticket_url(ticket)),
            ("Privacy record", _detail_url(ticket.pk)),
        ]
    else:
        cancel_url = reverse("privacy:settings")
        crumbs = [(SETTINGS_TITLE, cancel_url)]
    if request.method == "POST":
        if unavailable:
            form.add_error(None, unavailable)
        elif form.is_valid():
            try:
                apply()
            except ServiceRequest.DoesNotExist as exc:
                raise Http404 from exc
            except ValidationError as exc:
                _form_error(form, exc)
            else:
                messages.success(request, success)
                return redirect(next_url or cancel_url)

    def draw():
        return render(
            request,
            "privacy/action_form.html",
            {
                "page_title": title,
                "submit_label": title,
                "form": form,
                "cancel_url": cancel_url,
                "crumbs": [*crumbs, (title, None)],
                "note": note,
                "unavailable": unavailable,
                "destructive": destructive,
                "ticket": ticket,
                "contact": contact,
            },
        )

    if request.method == "POST":
        with one_reading():
            actor = reading_account(request)
            if ticket:
                _ticket(actor, ticket.pk)
            else:
                require_admin(actor)
            return draw()
    return draw()


def _posted(request):
    return request.POST if request.method == "POST" else None


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@_reading
def request_register(request, pk):
    actor = request.user
    ticket = _ticket(actor, pk)
    kind = request_kind(ticket)
    if not kind:
        raise Http404
    period = _period(actor, kind)
    unavailable = ""
    if selectors.history(actor, pk).exists():
        unavailable = "This ticket already has a registered privacy request."
    elif not period:
        unavailable = "Ask an administrator to set a response period for this request type."
    form = RegisterForm(
        _posted(request),
        initial={
            "expected_revision": ticket.revision,
            "period_revision": period and period.revision,
        },
    )
    note = (
        f"{RequestKind(kind).label} · {period.days} calendar days from receipt." if period else ""
    )
    return _action_form(
        request,
        form,
        title="Register privacy request",
        ticket=ticket,
        apply=lambda: services.register_request(actor=actor, ticket_id=pk, **form.cleaned_data),
        success="Privacy request registered.",
        note=note,
        unavailable=unavailable,
    )


REQUEST_ACTIONS = {
    "extend": (ExtendForm, services.extend_request, "Extend due date", "Due date extended."),
    "decide": (DecisionForm, services.decide_request, "Record decision", "Decision recorded."),
    "notify": (
        NotifyForm,
        services.notify_request,
        "Record notification",
        "Notification date recorded.",
    ),
    "correct": (CorrectForm, services.correct_request, "Correct record", "Correction recorded."),
}


def _request_action_state(action, record):
    if action == "extend":
        if record.decision or record.extended_to:
            return "A due date can be extended once, before the decision.", ""
        return "", f"Current due date is {record.due_on:%Y-%m-%d}."
    if action == "decide":
        return (
            "This request already has a decision." if record.decision else "",
            "The record shows who records the decision and when.",
        )
    if action == "notify":
        return (
            "Record one notification date after the decision."
            if not record.decision or record.notified_on
            else "",
            "Enter the date you told the person. This action records the date.",
        )
    return "", "Correct details already recorded. The original entries stay in History."


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@_reading
def request_action(request, pk, action):
    actor = request.user
    ticket = _ticket(actor, pk)
    record = selectors.history(actor, pk).first()
    if not record:
        raise Http404
    form_class, service, title, success = REQUEST_ACTIONS[action]
    unavailable, note = _request_action_state(action, record)
    if action == "correct":
        form = form_class(_posted(request), record=record)
    else:
        form = form_class(_posted(request), initial={"expected_revision": record.revision})

    def apply():
        values = form.arguments() if action == "correct" else form.cleaned_data
        service(actor=actor, ticket_id=pk, **values)

    return _action_form(
        request,
        form,
        title=title,
        ticket=ticket,
        apply=apply,
        success=success,
        note=note,
        unavailable=unavailable,
    )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@_reading
def check_record(request, pk, check_pk=None):
    actor = request.user
    ticket = _ticket(actor, pk)
    contact = None
    previous = None
    unavailable = ""
    if check_pk is not None:
        previous = get_object_or_404(selectors.verifications(actor, pk), pk=check_pk)
        contact = previous.contact
        if hasattr(previous, "replacement"):
            unavailable = "This check already has a correction. Open the current check."
    elif "contact" in request.GET:
        contact_id = whole_number(request.GET.get("contact"))
        if not contact_id:
            raise Http404
        contact = get_object_or_404(selectors.contacts(actor, pk), pk=contact_id)
    form = VerificationForm(_posted(request), actor=actor, ticket=ticket, previous=previous)
    if not unavailable and any(
        not form.fields[name].queryset.exists() for name in ("identity", "authority")
    ):
        unavailable = "Ask an administrator to add an active method for each check type."
    title = "Correct check" if previous else "Record check"
    contact_return = _ticket_url(ticket, contact) if contact and not previous else None
    return _action_form(
        request,
        form,
        title=title,
        ticket=ticket,
        contact=contact,
        apply=lambda: services.record_verification(
            actor=actor,
            ticket_id=pk,
            contact_id=contact.pk if contact else None,
            replaces_id=check_pk,
            **form.arguments(),
        ),
        success="Check corrected." if previous else "Check recorded.",
        cancel_url=contact_return,
        next_url=_ticket_url(ticket) if contact_return else None,
        unavailable=unavailable,
    )


@login_required
@require_safe
@_reading
def privacy_settings(request):
    actor = require_admin(request.user)
    periods = {period.kind: period for period in selectors.periods(actor)}
    return render(
        request,
        "privacy/settings.html",
        {
            "page_title": SETTINGS_TITLE,
            "periods": [(kind, label, periods.get(kind)) for kind, label in RequestKind.choices],
            "methods": Paginator(selectors.methods(actor, include_inactive=True), 25).get_page(
                request.GET.get("methods_page")
            ),
        },
    )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@_reading
def period_edit(request, kind):
    actor = require_admin(request.user)
    if kind not in RequestKind.values:
        raise Http404
    period = _period(actor, kind)
    form = PeriodForm(
        _posted(request),
        initial={
            "days": period and period.days,
            "expected_revision": period.revision if period else 0,
        },
    )
    return _action_form(
        request,
        form,
        title="Set response period",
        apply=lambda: services.set_period(actor=actor, kind=kind, **form.cleaned_data),
        success="Response period saved.",
        note=f"{RequestKind(kind).label}. This period applies to future registrations.",
    )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@_reading
def method_add(request):
    actor = require_admin(request.user)
    form = MethodForm(_posted(request))
    return _action_form(
        request,
        form,
        title="Add check method",
        apply=lambda: services.add_method(actor=actor, **form.cleaned_data),
        success="Check method added.",
    )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@_reading
def method_active(request, pk, active):
    actor = require_admin(request.user)
    method = get_object_or_404(selectors.methods(actor, include_inactive=True), pk=pk)
    form = MethodActiveForm(_posted(request), initial={"expected_revision": method.revision})
    title = "Restore check method" if active else "Retire check method"
    return _action_form(
        request,
        form,
        title=title,
        apply=lambda: services.set_method_active(
            actor=actor, method_id=pk, is_active=active, **form.cleaned_data
        ),
        success="Check method restored." if active else "Check method retired.",
        note=f"{method.name} · {method.get_kind_display()}.",
        unavailable="This method already has that status." if active == method.is_active else "",
        destructive=not active,
    )
