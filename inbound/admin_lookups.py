"""Lookups for lab-wide API configuration. The policy service checks the combined grants."""

from django.core.exceptions import PermissionDenied

from clients.models import Client, ClientSite
from core.lookups import Lookup, register
from taxonomy.models import RequestCategory

from . import services


def clients():
    return Client.objects.filter(is_active=True)


def sites():
    return ClientSite.objects.filter(is_active=True, client__is_active=True).select_related(
        "client"
    )


def categories():
    return RequestCategory.objects.filter(
        parent__isnull=False, is_active=True, is_restricted=False
    ).select_related("parent")


def fields():
    return (
        services.order_fields()
        .filter(template__category__in=categories())
        .select_related("template")
    )


def client_label(client):
    return f"{client.name} ({client.account_number})" if client.account_number else client.name


def site_label(site):
    code = f" ({site.code})" if site.code else ""
    return f"{site.client.name} / {site.name}{code}"


def category_label(category):
    return f"{category.parent.name} / {category.name}" if category.parent_id else category.name


def field_label(field):
    return f"{field.template.name} / {field.label} ({field.key})"


def require_admin_setup(actor):
    if not services.can_manage(actor):
        raise PermissionDenied(
            "Inbound API setup requires an administrator with access to every region."
        )


def setup(queryset):
    def allowed(request):
        require_admin_setup(request.user)
        return queryset()

    return allowed


register(
    Lookup(
        "inbound-clients",
        setup(clients),
        ("name", "account_number"),
        ("name", "pk"),
        label=client_label,
    )
)
register(
    Lookup(
        "inbound-sites",
        setup(sites),
        ("client__name", "client__account_number", "name", "code"),
        ("client__name", "name", "pk"),
        label=site_label,
    )
)
register(
    Lookup(
        "inbound-categories",
        setup(categories),
        ("parent__name", "name", "key"),
        ("parent__name", "name", "pk"),
        label=category_label,
    )
)
register(
    Lookup(
        "inbound-order-fields",
        setup(fields),
        ("template__name", "label", "key"),
        ("template__name", "position", "pk"),
        label=field_label,
    )
)
