"""Starting emergency access (desk.emergency): the pages that say what it gives and ask why, with
Confirm it is you, for the patient information on a ticket (`request_emergency`) and for opening a
restricted ticket (`request_emergency_open`).

The patient-information page is drawn in one reading (core.concurrency.one_reading) with the
account read in it: a ticket the account may not open (desk.selectors.openable_requests: one it may
read, or a restricted ticket it opened with emergency access) answers 404, an account that may not
use emergency access 403.
An account that can see the patient information already, or has a use in force on the ticket, is
told so and offered no form, as is one for which the ticket holds no patient information hidden.
A form sent is checked for access (the ticket, the capability) before its password, and one with
nothing left to start (a use in force, the capability to view patient information, nothing hidden)
returns to the ticket or draws the page again, checking no password; otherwise it is decided
by desk.emergency.start, which holds the account and reads it and the ticket again as they stand;
a refusal draws the page again from a new reading, with what was typed and the confirmation fields
as accounts.confirmation draws a refused form (none once its confirmation was accepted).

The page that opens a restricted ticket is reached from Find, by the ticket's number. To a staff
account that may not use emergency access, a ticket it cannot open answers 404, as everywhere, so
the page says nothing about which tickets exist; one it can read answers 403. To an eligible account
it shows only the ticket's number and team: told so and offered no form when it can open the ticket
already (its use in force included), otherwise the form. A form sent is decided the same way before
its password is checked: one with nothing left to start draws the page again (the ticket can be
read) or returns to the ticket (a use is in force), checking no password. Otherwise
desk.emergency.start decides, reading the account and the ticket again as they stand.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_http_methods

from accounts.roles import require_staff
from core.concurrency import one_reading, reading_account
from locations.timezones import display_time, reader_zone

from . import emergency
from .forms import EmergencyAccessForm
from .models import EmergencyAccess, EmergencyKind, ServiceRequest
from .selectors import emergency_requests, openable_requests, staff_requests
from .views import _back, _errors, _openable_or_404, _queue_url, _record_url


def _local(request, moment):
    return display_time(moment, reader_zone(request), "H:i")


def _typed(request):
    """What was typed in a form sent with nothing left to start, to show again if the page offers
    the form after all: the reason and the explanation, never a confirmation field."""
    return {name: request.POST.get(name, "") for name in ("reason", "explanation")}


def _patient_ticket(account, pk):
    ticket = _openable_or_404(account, pk)
    if ticket.work_only:
        raise Http404("No such ticket.")
    return ticket


def _draw(request, pk, form, initial=None):
    with one_reading():
        account = reading_account(request)
        require_staff(account)
        ticket = _patient_ticket(account, pk)
        if not emergency.is_eligible(account):
            raise PermissionDenied(emergency.NOT_ELIGIBLE)
        if form is None:
            # Drawn in the reading, so the confirmation fields it asks for match the account.
            form = EmergencyAccessForm(initial=initial)
        grant = emergency.patient_grant(account, ticket.pk)
        hidden = grant is None and emergency.has_hidden_patient_information(ticket)
        record_url = _record_url(ticket, _back(request))
        context = {
            "page_title": f"Emergency access: {ticket.number}",
            "req": ticket,
            "form": form if hidden else None,
            "nothing_hidden": grant is None and not hidden,
            "holds": grant == emergency.BY_CAPABILITY,
            "use": grant if grant not in (None, emergency.BY_CAPABILITY) else None,
            "minutes": emergency.MINUTES,
            "cancel_url": record_url,
            "list_query": _back(request),
            "crumbs": [
                ("Tickets", _queue_url(_back(request))),
                (ticket.number, record_url),
                ("Emergency access", None),
            ],
        }
        response = render(request, "desk/emergency_access.html", context)
    add_never_cache_headers(response)  # a refused form shows what was typed again
    return response


@transaction.non_atomic_requests  # one_reading and the service open their own transactions
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def request_emergency(request, pk):
    require_staff(request.user)
    if request.method == "POST":
        # Access is decided before the form checks a password (accounts.confirmation): a request
        # refused here checks none. So is a form with nothing left to start (a use in force,
        # perhaps started in another tab, the capability to view patient information, or nothing
        # hidden any more): it checks no password either.
        ticket = _patient_ticket(request.user, pk)
        if not emergency.is_eligible(request.user):
            raise PermissionDenied(emergency.NOT_ELIGIBLE)
        grant = emergency.patient_grant(request.user, ticket.pk)
        if isinstance(grant, EmergencyAccess):
            messages.info(request, _already(request, grant))
            return redirect(_record_url(ticket, _back(request)))
        if grant is not None or not emergency.has_hidden_patient_information(ticket):
            return _draw(request, pk, None, initial=_typed(request))
    form = EmergencyAccessForm(request.POST) if request.method == "POST" else None
    if form is not None and form.is_valid():
        try:
            use = emergency.start(
                actor=request.user,
                ticket_id=pk,
                reason=form.cleaned_data["reason"],
                explanation=form.cleaned_data["explanation"],
            )
        except ServiceRequest.DoesNotExist:
            raise Http404("No such ticket.") from None
        except emergency.AlreadyInForce as exc:
            messages.info(request, _already(request, exc.use))
            return redirect(_record_url(exc.use.ticket, _back(request)))
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(
                request,
                f"Emergency access started. You can reveal the patient information on "
                f"{use.ticket.number} until {_local(request, use.ends_at)}.",
            )
            return redirect(_record_url(use.ticket, _back(request)))
    return _draw(request, pk, form)


# Opening a restricted ticket -----------------------------------------------------------------


def _open_access(account, pk):
    """The ticket for the page that opens a restricted ticket, decided for `account` as read: 404
    for a ticket it cannot open unless it may use emergency access (so nothing is said about which
    tickets exist) and for a missing one; 403 for one it can read but may not use emergency access
    for. Returns (ticket, openable)."""
    openable = openable_requests(account).filter(pk=pk).exists()
    if openable and not emergency.is_eligible(account):
        raise PermissionDenied(emergency.NOT_ELIGIBLE)
    ticket = emergency_requests(account).select_related("team").filter(pk=pk).first()
    if ticket is None:
        raise Http404("No such ticket.")
    return ticket, openable


def _already(request, use):
    end = _local(request, use.ends_at)
    return f"Your emergency access to this ticket is already in force until {end}."


def _draw_open(request, pk, form, initial=None):
    with one_reading():
        account = reading_account(request)
        require_staff(account)
        ticket, openable = _open_access(account, pk)
        if form is None:
            # In the reading, as the patient-information page, with what was typed in a form
            # sent with nothing left to start (`initial`), should the form be offered again.
            form = EmergencyAccessForm(initial=initial)
        readable = openable and staff_requests(account).filter(pk=ticket.pk).exists()
        use = None if readable or not openable else emergency.opening(account, ticket.pk)
        ticket_url = reverse("desk:request-detail", args=[ticket.pk])
        context = {
            "page_title": f"Emergency access: {ticket.number}",
            "number": ticket.number,
            "team": ticket.team.name,
            "form": None if openable else form,
            "readable": readable,
            "use": use,
            "minutes": emergency.MINUTES,
            "ticket_url": ticket_url,
            "cancel_url": reverse("desk:request-find"),
            "crumbs": [
                ("Tickets", reverse("desk:request-list")),
                ("Find", reverse("desk:request-find")),
                (f"Emergency access: {ticket.number}", None),
            ],
        }
        response = render(request, "desk/emergency_open.html", context)
    add_never_cache_headers(response)  # a refused form shows what was typed again
    return response


@transaction.non_atomic_requests  # one_reading and the service open their own transactions
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def request_emergency_open(request, pk):
    require_staff(request.user)
    if request.method == "POST":
        # Access is decided before the form checks a password (accounts.confirmation): a request
        # refused here checks none, and a ticket the account cannot open stays a 404 to anyone
        # who may not use emergency access. So is a form with nothing left to start (the person
        # joined the team, the category stopped being restricted, or another tab started a use):
        # it checks no password either.
        ticket, openable = _open_access(request.user, pk)
        if openable:
            use = emergency.opening(request.user, ticket.pk)
            if use is not None:
                messages.info(request, _already(request, use))
                return redirect("desk:request-detail", pk=ticket.pk)
            return _draw_open(request, pk, None, initial=_typed(request))
    form = EmergencyAccessForm(request.POST) if request.method == "POST" else None
    if form is not None and form.is_valid():
        try:
            use = emergency.start(
                actor=request.user,
                ticket_id=pk,
                reason=form.cleaned_data["reason"],
                explanation=form.cleaned_data["explanation"],
                kind=EmergencyKind.RESTRICTED_TICKET,
            )
        except ServiceRequest.DoesNotExist:
            raise Http404("No such ticket.") from None
        except emergency.AlreadyInForce as exc:
            messages.info(request, _already(request, exc.use))
            return redirect("desk:request-detail", pk=exc.use.ticket_id)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(
                request,
                f"Emergency access started. You can read {use.ticket.number} until "
                f"{_local(request, use.ends_at)}.",
            )
            return redirect("desk:request-detail", pk=use.ticket_id)
    return _draw_open(request, pk, form)
