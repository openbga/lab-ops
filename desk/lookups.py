"""Remote option lists the request forms and filters use (core.lookups). Staff only; a site or
contact is labelled with its organization so a user can find it by either name. The forms still
check that a site or contact belongs to the request's organization."""

from django.http import Http404
from django.shortcuts import get_object_or_404

from core.ids import whole_number
from core.lookups import Lookup, RemoteSelectMultiple, model, register, staff, staff_label
from region_access.clients import staff_clients

from .selectors import staff_requests

MENTION_LOOKUP = "ticket-mention-colleagues"


class MentionSelect(RemoteSelectMultiple):
    """Keep the lookup tied to the ticket and the account that opened the composer."""

    scope = ""

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs["data-vr-lookup"] += self.scope
        return attrs


def _mention_colleagues(request):
    from .following import mention_recipients

    if request.GET.get("viewer") != str(request.user.pk):
        raise Http404("No such ticket.")
    ticket = get_object_or_404(
        staff_requests(request.user), pk=whole_number(request.GET.get("ticket"))
    )
    return mention_recipients(request.user, ticket)


def _with_client(obj):
    return f"{obj.name} · {obj.client.name}"


register(
    Lookup(
        "desk-sites",
        staff(
            lambda request: (
                model("clients.ClientSite")
                .objects.filter(
                    is_active=True, client__is_active=True, client__in=staff_clients(request.user)
                )
                .select_related("client")
            )
        ),
        ("name", "code", "client__name", "client__account_number"),
        ("client__name", "name", "pk"),
        label=_with_client,
    )
)
register(
    Lookup(
        "desk-contacts",
        staff(
            lambda request: (
                model("clients.ClientContact")
                .objects.filter(
                    is_active=True, client__is_active=True, client__in=staff_clients(request.user)
                )
                .select_related("client")
            )
        ),
        ("name", "role", "email", "client__name", "client__account_number"),
        ("client__name", "name", "pk"),
        label=_with_client,
    )
)
register(
    Lookup(
        MENTION_LOOKUP,
        staff(_mention_colleagues),
        ("username", "first_name", "last_name"),
        ("first_name", "last_name", "username", "pk"),
        label=staff_label,
    )
)
