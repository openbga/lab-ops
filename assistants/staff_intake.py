"""Log a staff ticket for a known organization after connection authorization."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.views.decorators.debug import sensitive_variables

from accounts.roles import require_staff
from clients.models import Client, ClientSite
from desk import services
from desk.models import EntryKind
from region_access.clients import staff_clients
from taxonomy import terms
from taxonomy.services import offered_categories

from .schema import Result, Unavailable, page


def _categories():
    # The offer without a privacy worker excludes that preset regardless of capability.
    return offered_categories().filter(is_restricted=False)


def ticket_categories(context, args):
    require_staff(context.user)
    rows, following = page(
        _categories().select_related("default_team"), args["offset"], args["limit"]
    )
    return Result(
        [
            {
                "category": category.key,
                "name": category.name,
                "category_terms": terms.drawn([category]),
                "complaint": category.is_complaint,
                "team": category.default_team.name if category.default_team_id else None,
                "priority": category.default_priority,
            }
            for category in rows
        ],
        next_offset=following,
    )


@sensitive_variables()
def log_ticket(context, args):
    if not context.connection_id or context.user.client_id is not None:
        raise Unavailable()
    try:
        client = staff_clients(context.user).get(pk=args["client_id"], is_active=True)
        site = None
        if "site_id" in args:
            site = client.sites.get(pk=args["site_id"], is_active=True)
        category = _categories().filter(key=args["category"]).first()
        if category is None:
            raise ValidationError({"category": "Choose an available category."})
        return services.create_request(
            actor=context.user,
            assistant_connection_id=context.connection_id,
            client=client,
            site=site,
            category=category,
            drawn_terms=args["category_terms"],
            channel=args["channel"],
            subject=args["subject"],
            first_entry_kind=EntryKind.NOTE,
            first_entry_body=args["body"],
        )
    except Client.DoesNotExist, ClientSite.DoesNotExist, PermissionDenied:
        raise Unavailable() from None
