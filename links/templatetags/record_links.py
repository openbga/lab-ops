"""The Links sections on a request page and an organization page.

{% load record_links %}
{% request_links request user %}   the request's links, as the reader may see them
{% client_links client user %}     an organization's links
"""

from django import template
from django.urls import reverse

from accounts.roles import ROLES, has_role
from desk.emergency import opening, sees_patient_information
from inbound.snapshots import visible_on
from links.access import client_link_rows, request_link_rows
from links.services import can_see_person_links

register = template.Library()


@register.inclusion_tag("links/request_links_panel.html")
def request_links(service_request, user):
    # Find by patient key needs the capability; the rows also show to emergency access in force
    # on this ticket (desk.emergency).
    work_only = getattr(service_request, "work_only", False)
    may_see_person = not work_only and can_see_person_links(user)
    emergency = (
        not work_only and not may_see_person and sees_patient_information(user, service_request.pk)
    )
    current, removed = request_link_rows(
        service_request, may_see_person=may_see_person or emergency
    )
    if emergency:
        # Emergency access reveals the current keys only: removed person-level links stay
        # placeholders, and their rows link to no link page and offer no removal (the template).
        _, removed = request_link_rows(service_request, may_see_person=False)
    reference = (service_request.client_reference or "").strip()
    linked_identifiers = {row.identifier.casefold() for row in current if row.identifier}
    # A restricted ticket opened by emergency access (desk.emergency.opening) is only read: no
    # action, and no row links to a link page, which reads the tickets the person may read.
    opened = work_only or opening(user, service_request.pk) is not None
    return {
        "service_request": service_request,
        "snapshots": visible_on(service_request) if current else [],
        "current": current,
        "removed": removed,
        "may_see_person": may_see_person,
        # Find by patient key is an action of the desk, not of this ticket: not offered where the
        # panel is only read.
        "person_search": may_see_person and not opened,
        "client_reference": reference,
        "reference_linked": reference.casefold() in linked_identifiers,
        "add_url": reverse("link_records:request-link-add", args=[service_request.pk]),
        "is_staff": has_role(user, *ROLES),
        # A closed request's links are frozen (links.services.require_open): no actions.
        "can_change": has_role(user, *ROLES) and service_request.status != "closed" and not opened,
        "link_pages": not opened,
        "empty_body": "No record is linked to this ticket."
        if opened
        else "Link the orders, samples, reports or other records this ticket is about.",
        "is_closed": service_request.status == "closed",
    }


@register.inclusion_tag("links/client_links_panel.html")
def client_links(client, user):
    current, removed = client_link_rows(client)
    return {
        "client": client,
        "current": current,
        "removed": removed,
        "add_url": reverse("link_records:client-link-add", args=[client.pk]),
    }
