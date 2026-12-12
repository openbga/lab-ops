"""Personal notice subscriptions on a staff ticket."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

from core.ids import whole_number

from . import following
from .models import ServiceRequest
from .selectors import staff_requests
from .views import _after_change


@login_required
@require_POST
def follow(request, pk):
    ticket = get_object_or_404(staff_requests(request.user), pk=pk)
    action = request.GET.get("action")
    version = whole_number(request.POST.get("expected_version"))
    if action not in ("follow", "unfollow") or version is None:
        messages.error(request, "Try the follow action again from the ticket.")
        return _after_change(request, ticket)
    try:
        following.set_following(
            actor=request.user,
            ticket=ticket,
            following=action == "follow",
            expected_version=version,
        )
    except ServiceRequest.DoesNotExist:
        raise Http404("No such ticket.") from None
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(
            request, "Following this ticket." if action == "follow" else "Ticket unfollowed."
        )
    return _after_change(request, ticket)
