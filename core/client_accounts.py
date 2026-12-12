"""Client accounts. One owner's active organizations and only their readable tickets."""

from datetime import timedelta

from django.core.paginator import Paginator
from django.db.models import Count, Exists, F, Max, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce

from . import dashboards
from .lists import list_rows

ORGANIZATIONS = {"account_owner": "me", "active": "yes"}
TICKETS = {"view": "all", "account_owner": "me"}
OPEN = {**TICKETS, "status": "active"}
ROUTE = "desk:request-list"
CLIENTS = "clients:client-list"
COLUMNS = {
    "open_count": "Open tickets",
    "logged": "Tickets logged",
    "complaints": "Complaints",
    "late": "Resolved late",
}


def _waiting(reading):
    from desk.lists import waiting_for_answer
    from desk.selectors import staff_requests

    scoped = staff_requests(reading.user, roles=reading.roles)
    return Q(Exists(waiting_for_answer(scoped.filter(pk=OuterRef("pk")))))


def _undecided(reading):
    from desk.lists import complaint_undecided

    return complaint_undecided()


def _portal_before(reading):
    # The filter uses an exclusive end for the last day of access.
    return reading.today + timedelta(days=31)


def _expiring_accounts(reading):
    from clients.account_filters import ending_before

    return Q(portal_accesses__in=ending_before(_portal_before(reading)))


def _owns(reading):
    return reading.owns_clients


def board():
    tickets = dashboards.Row(
        audience=_owns,
        key="account-tickets",
        link_parts=True,
        label="Open tickets for my organizations",
        area="desk",
        route=ROUTE,
        params=lambda reading: OPEN,
        query=dashboards._tickets,
        oldest=lambda reading: "created_at",
        oldest_label="Oldest logged",
        definition=lambda reading: (
            "Open or waiting tickets for active organizations you own. Overdue means a service "
            "clock is past due. Waiting for our answer means the client's latest reply or logged "
            "contact has no reply or successful contact from the laboratory since."
        ),
        icon="inbox",
        tone="info",
        parts=(
            dashboards.Part(
                "overdue", "overdue", dashboards._clock("overdue"), {"clock": "overdue"}
            ),
            dashboards.Part(
                "waiting", "waiting for our answer", _waiting, {"answer": "waiting"}, "warning"
            ),
        ),
    )
    complaints = dashboards.Row(
        audience=_owns,
        key="account-complaints",
        link_parts=True,
        label="Open complaints for my organizations",
        area="desk",
        route=ROUTE,
        params=lambda reading: {**OPEN, "complaint": "yes", "unrestricted": "yes"},
        query=dashboards._tickets,
        oldest=lambda reading: "created_at",
        oldest_label="Oldest logged",
        definition=lambda reading: (
            "Open or waiting complaints for active organizations you own, excluding restricted "
            "categories. No decision recorded means nobody has decided whether to investigate."
        ),
        icon="exclamation-triangle",
        tone="warning",
        unit=("complaint", "complaints"),
        parts=(
            dashboards.Part(
                "undecided",
                "with no decision recorded",
                _undecided,
                {"complaint": "undecided"},
                "hold",
            ),
        ),
    )
    access = dashboards.Row(
        audience=_owns,
        key="account-access",
        label="Organizations with portal access ending within 30 days",
        area="clients",
        route=CLIENTS,
        params=lambda reading: {
            **ORGANIZATIONS,
            "portal_before": _portal_before(reading).isoformat(),
        },
        query=dashboards._organizations,
        definition=lambda reading: (
            "Active organizations you own where an active portal account still has access and "
            "its last day is today or within the next 30 days. Each organization counts once, "
            "even if several accounts need attention."
        ),
        icon="clock-history",
        tone="warning",
        unit=("organization", "organizations"),
        parts=(
            dashboards.Part(
                "expiring",
                ("portal account", "portal accounts"),
                _expiring_accounts,
                tone="warning",
                count_field="portal_accesses",
            ),
        ),
    )
    contacts = dashboards.Row(
        audience=_owns,
        key="account-no-contact",
        label="Organizations without an active contact",
        area="clients",
        route=CLIENTS,
        params=lambda reading: {**ORGANIZATIONS, "contacts": "none"},
        query=dashboards._organizations,
        definition=lambda reading: "Active organizations you own with no active contact on file.",
        icon="building",
        tone="warning",
        unit=("organization", "organizations"),
        status="Incomplete",
    )
    return dashboards.Dashboard(
        key="client-accounts",
        title="Client accounts",
        offer_new_client=True,
        audience=lambda reading: reading.owns_clients or "account_manager" in reading.roles,
        sections=(
            dashboards.Section("work", "Your work", (tickets, complaints)),
            dashboards.Section("risk", "At risk", (access, contacts)),
        ),
        details=details,
        template="core/client_accounts.html",
    )


def _last_entry(also_contacts=False):
    from desk.models import EntryKind, RequestEntry
    from desk.visibility import CLIENT_VISIBLE

    visible = CLIENT_VISIBLE
    if also_contacts:
        visible = visible | Q(kind=EntryKind.CONTACT)
    return Subquery(
        RequestEntry.objects.filter(visible, request_id=OuterRef("pk"))
        .order_by("-created_at", "-pk")
        .values("created_at")[:1]
    )


def _longest(tickets, reading):
    from desk.local_days import age_days
    from desk.models import Status

    waiting = (
        tickets.filter(status__in=(Status.OPEN, Status.WAITING_THIRD_PARTY))
        .annotate(waiting_since=Coalesce(_last_entry(), F("created_at")))
        .order_by("waiting_since", "pk")
        .values("pk", "number", "client__name", "waiting_since")
    )
    if reading.multiple_labs:
        waiting = waiting.annotate(wait_days=age_days("waiting_since", reading.now))
    return list(waiting[:5])


def _service(reading, tickets, params):
    """Sort all organizations on scoped open volume. Only read the historical figures and
    latest interactions for this page, grouped across all ten organizations at once."""
    from desk.date_filters import between_dates
    from desk.lists import ACTIVE
    from desk.performance import resolution_result

    open_counts = (
        tickets.filter(status__in=ACTIVE, client_id=OuterRef("pk"))
        .order_by()
        .values("client_id")
        .annotate(total=Count("pk"))
        .values("total")
    )
    clients = list_rows(ORGANIZATIONS, **dashboards._organizations(reading))
    ranked = (
        clients.annotate(open_count=Coalesce(Subquery(open_counts), 0))
        .order_by("-open_count", "name", "pk")
        .values("pk", "name", "open_count")
    )
    page = Paginator(ranked, 10).get_page(params.get("page"))
    first = reading.today - timedelta(days=89)
    ordinary = Q(category__is_restricted=False)
    logged = ordinary & between_dates("created_at", first, reading.today)
    late = (
        ordinary & between_dates("resolved_at", first, reading.today) & resolution_result("missed")
    )
    figures = (
        tickets.filter(client_id__in=[org["pk"] for org in page])
        .order_by()
        .values("client_id")
        .annotate(
            logged=Count("pk", filter=logged),
            complaints=Count("pk", filter=logged & Q(is_complaint=True)),
            late=Count("pk", filter=late),
            last_contact=Max(_last_entry(also_contacts=True)),
        )
    )
    by_client = {row["client_id"]: row for row in figures}
    created = {
        "created_from": first.isoformat(),
        "created_to": reading.today.isoformat(),
        "unrestricted": "yes",
    }
    filters = {
        "open_count": {"status": "active"},
        "logged": created,
        "complaints": {**created, "complaint": "yes"},
        "late": {
            "resolution": "missed",
            "resolved_from": first.isoformat(),
            "resolved_to": reading.today.isoformat(),
            "unrestricted": "yes",
        },
    }
    for org in page:
        org.update(by_client.get(org["pk"], {}))
        org["counts"] = [
            {
                "count": org.get(key, 0),
                "label": label,
                "url": dashboards.list_url(ROUTE, {**TICKETS, "client": org["pk"], **filters[key]}),
            }
            for key, label in COLUMNS.items()
        ]
    return page


def details(reading, params):
    from desk.selectors import staff_requests

    if not reading.owns_clients:
        return {"unassigned": True}
    tickets = staff_requests(reading.user, roles=reading.roles).filter(
        client__account_owner=reading.user, client__is_active=True
    )
    return {
        "longest": _longest(tickets, reading),
        "columns": COLUMNS.values(),
        "service": _service(reading, tickets, params),
    }
