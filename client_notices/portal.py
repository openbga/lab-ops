"""The notices and acknowledgement history available to one client portal account."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from clients.portal import client_required
from core.concurrency import one_reading, reading_account

from . import selectors, services


def pending_acknowledgements(recipients):
    return recipients.filter(
        notice__requires_acknowledgement=True,
        acknowledgement__isnull=True,
    ).count()


def _reader(request):
    reader = reading_account(request)
    if reader.client_id is None or not reader.is_active:
        raise PermissionDenied("The client portal is for client accounts.")
    return reader


@never_cache
@transaction.non_atomic_requests
@client_required
@require_safe
def notices(request):
    with one_reading():
        recipients = selectors.portal_recipients(_reader(request))
        return render(
            request,
            "client_notices/portal/list.html",
            {
                "page_title": "Notices",
                "page_obj": Paginator(recipients, 25).get_page(request.GET.get("page")),
                "pending_notice_count": pending_acknowledgements(recipients),
            },
        )


@never_cache
@transaction.non_atomic_requests
@client_required
@require_http_methods(["GET", "HEAD", "POST"])
def notice(request, pk):
    error = None
    if request.method == "POST":
        recipient = get_object_or_404(selectors.portal_recipients(request.user), notice_id=pk)
        try:
            services.acknowledge(request.user, recipient.notice)
        except PermissionDenied as exc:
            # A notice withdrawn or out of scope at the locked check is the same as a missing one.
            raise Http404("No such notice.") from exc
        except ValidationError:
            error = "This notice does not ask for acknowledgement."
        else:
            messages.success(request, "Notice acknowledged.")
            return redirect("portal:notice", pk=pk)

    with one_reading():
        recipient = get_object_or_404(selectors.portal_recipients(_reader(request)), notice_id=pk)
        acknowledgement = getattr(recipient, "acknowledgement", None)
        return render(
            request,
            "client_notices/portal/detail.html",
            {
                "page_title": recipient.notice.title,
                "notice": recipient.notice,
                "recipient": recipient,
                "acknowledgement": acknowledgement,
                "can_acknowledge": recipient.notice.requires_acknowledgement
                and acknowledgement is None,
                "acknowledgement_error": error,
            },
            status=422 if error else 200,
        )
