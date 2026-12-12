"""Review the two tickets before closing one as a duplicate."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.directory import human_accounts
from accounts.models import User
from core.concurrency import one_reading, reading_account
from core.forms import StyledForm

from . import services, views
from .forms import RevisionForm, ticket_revision
from .selectors import staff_requests

TITLE = "Mark as duplicate"
REVIEW_SALT = "desk.duplicate.review"
UNAVAILABLE = "That ticket is unavailable. Check the number and try again."
STALE = "A ticket changed. Cancel, reload the ticket and review both tickets again."


class LookupForm(RevisionForm):
    number = forms.RegexField(
        regex=r"(?i)^REQ-[0-9]{6,}\Z",
        error_messages={"invalid": UNAVAILABLE},
        label="Ticket number to continue",
        max_length=20,
        help_text="Include REQ- and any leading zeros in the ticket number.",
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )

    def refuse_lookup(self, message):
        # Do not repeat a number we could not verify in the actor's current scope.
        self.add_error(None, message)
        self.data = self.data.copy()
        self.data["number"] = ""


class ReviewForm(StyledForm, forms.Form):
    review = forms.CharField(widget=forms.HiddenInput)
    reason = forms.CharField(
        help_text="Explain why the tickets match. The reason goes in the audit history.",
        widget=forms.Textarea(attrs={"rows": 3}),
    )


def _scope(request):
    actor = reading_account(request)
    if not human_accounts(User.objects.filter(pk=actor.pk)).exists():
        raise PermissionDenied
    return staff_requests(actor).select_related("client")


def _page(request, ticket, form, continuing=None, *, stale=False):
    list_query = views._back(request)
    record = views._record_url(ticket, list_query)
    return render(
        request,
        "desk/request_duplicate.html",
        {
            "page_title": TITLE,
            "crumbs": [
                ("Tickets", views._queue_url(list_query)),
                (ticket.number, record),
                (TITLE, None),
            ],
            "cancel_url": record,
            "list_query": list_query,
            "req": ticket,
            "continuing": continuing,
            "form": form,
            "stale": stale,
        },
    )


def _lookup(request, pk):
    tickets = _scope(request)
    ticket = get_object_or_404(tickets, pk=pk)
    if not services.can_mark_duplicate(ticket):
        raise PermissionDenied
    seen = ticket_revision(request, ticket)
    form = LookupForm(
        request.POST if request.method == "POST" else None, initial={"expected_revision": seen}
    )
    if not form.is_bound:
        return _page(request, ticket, form)
    if seen != ticket.revision:
        form.refuse_lookup(services.STALE)
        return _page(request, ticket, form, stale=True)
    if not form.is_valid():
        return _page(request, ticket, form)

    continuing = tickets.filter(
        number=form.cleaned_data["number"].upper(), client_id=ticket.client_id
    ).first()
    if continuing is None:
        form.refuse_lookup(UNAVAILABLE)
        return _page(request, ticket, form)
    try:
        services.validate_duplicate(ticket, continuing)
    except ValidationError as exc:
        form.add_error("number", exc)
        return _page(request, ticket, form)

    token = signing.dumps(
        (request.user.pk, ticket.pk, seen, continuing.pk, continuing.revision), salt=REVIEW_SALT
    )
    return _page(request, ticket, ReviewForm(initial={"review": token}), continuing)


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def request_duplicate(request, pk):
    if request.method != "POST" or "review" not in request.POST:
        with one_reading():
            return _lookup(request, pk)

    tokens = request.POST.getlist("review")
    if len(tokens) != 1:
        raise PermissionDenied
    try:
        actor_id, source_id, seen, target_id, target_seen = signing.loads(
            tokens[0], salt=REVIEW_SALT
        )
    except signing.BadSignature:
        raise PermissionDenied from None
    if actor_id != request.user.pk or source_id != pk:
        raise PermissionDenied

    def read_pair():
        pair = _scope(request).in_bulk([pk, target_id])
        if len(pair) != 2:
            raise Http404
        source, target = pair[pk], pair[target_id]
        stale = (seen, target_seen) != (source.revision, target.revision)
        return source, target, stale

    form = ReviewForm(request.POST)
    with one_reading():
        ticket, continuing, stale = read_pair()
        if stale:
            form.add_error(None, STALE)
            return _page(request, ticket, form, continuing, stale=True)
        if not form.is_valid():
            return _page(request, ticket, form, continuing)

    try:
        services.mark_duplicate(
            actor=request.user,
            request=ticket,
            expected_revision=seen,
            continuing=continuing,
            continuing_revision=target_seen,
            reason=form.cleaned_data["reason"],
        )
    except ValidationError as exc:
        # Scope can change while waiting for the locks. Never renew the review on refusal.
        with one_reading():
            ticket, continuing, stale = read_pair()
            views._errors(form, ValidationError(STALE) if stale else exc)
            return _page(request, ticket, form, continuing, stale=stale)

    messages.success(request, "Ticket closed as a duplicate.")
    with one_reading():
        if _scope(request).filter(pk=pk).exists():
            return redirect(views._record_url(ticket, views._back(request)))
        return redirect(views._queue_url(views._back(request)))
