"""Dashboard and settings access at their direct addresses, including the scope of a ticket."""

from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.dashboard_settings import ACTION
from core.models import AuditEvent, DashboardSettings, LabModule
from desk import emergency, services
from desk.models import ContactDirection, EmergencyKind, Status
from desk.story import happened_at
from desk.tests.test_contract import new_request, seen
from desk.tests.test_my_work_filters import contact
from service_levels.models import RequestClock
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership
from teams.services import remove_member

pytestmark = pytest.mark.django_db

STAFF = ("technical", "client_services", "account_manager", "supervisor", "admin")
AUDIENCES = (*STAFF, "anonymous", "inactive", "no-role", "superuser", "portal")
DESK = {"my-open", "waiting-for-answer", "complaints-undecided", "unassigned", "waiting-on-client"}
MODULE_LISTS = {
    "nonconformance": {"nonconformance:action-list", "nonconformance:capa-action-list"},
    "documents": {"documents:to-read"},
    "internal_audits": {"internal_audits:finding-list"},
}


def sign_in(client, audience, staff, portal_user, client_org):
    if audience == "anonymous":
        return
    if audience == "portal":
        actor = portal_user(client_org)
    elif audience in STAFF or audience == "inactive":
        actor = staff("review-worker", "admin" if audience == "inactive" else audience)
    elif audience == "superuser":
        actor = User.objects.create_superuser("review-owner", password="example owner password")
    else:
        actor = User.objects.create_user("review-unassigned", password="example account password")
    client.force_login(actor)
    if audience == "inactive":
        User.objects.filter(pk=actor.pk).update(is_active=False)


def sign_in_redirect(response):
    assert response.status_code == 302
    assert urlsplit(response.url).path == reverse("account_login")


@pytest.mark.parametrize("audience", AUDIENCES)
def test_dashboard_direct_addresses(client, staff, portal_user, client_org, audience):
    sign_in(client, audience, staff, portal_user, client_org)
    for query in ({}, {"dashboard": "my-work"}, {"dashboard": "unknown-dashboard"}):
        for method in (client.get, client.head):
            response = method(reverse("dashboard"), query)
            if audience in ("anonymous", "inactive"):
                sign_in_redirect(response)
            elif audience == "portal":
                assert response.status_code == 302 and response.url == reverse("portal:home")
            elif audience in ("superuser", "no-role"):
                assert response.status_code == 403
            elif query.get("dashboard") == "unknown-dashboard":
                assert response.status_code == 404
            else:
                assert response.status_code == 200
                oversight = not query and audience in ("admin", "supervisor")
                assert response.context["board"].key == (
                    "desk-oversight" if oversight else "my-work"
                )
                assert response.context["can_change_settings"] is (audience == "admin")


@pytest.mark.parametrize("audience", AUDIENCES)
def test_settings_direct_addresses(client, staff, portal_user, client_org, audience):
    sign_in(client, audience, staff, portal_user, client_org)
    url = reverse("dashboard-settings")
    payload = {
        "complaint_days": "5",
        "waiting_on_client_days": "14",
        "reason": "The synthetic team reviews its queue fortnightly.",
        "expected_revision": "0",
    }
    for method in (client.get, client.head, client.post):
        response = method(url, payload if method == client.post else {})
        if audience in ("anonymous", "inactive"):
            sign_in_redirect(response)
        elif audience != "admin":
            assert response.status_code == 403
        elif method == client.post:
            assert response.status_code == 302 and response.url == reverse("dashboard")
        else:
            assert response.status_code == 200
        expected_writes = int(audience == "admin" and method == client.post)
        assert DashboardSettings.objects.count() == expected_writes
        assert AuditEvent.objects.filter(action=ACTION).count() == expected_writes


@pytest.mark.parametrize("role", STAFF)
def test_drawn_rows_link_to_lists_available_to_this_role(client, staff, role):
    client.force_login(staff("review-worker", role))
    audience_rows = DESK | {"to-decide", "my-tasks", "due"}
    if role in ("admin", "client_services", "account_manager"):
        audience_rows.add("no-contact")

    for module in MODULE_LISTS:
        LabModule.objects.update_or_create(key=module, defaults={"is_enabled": True})
    dashboard = reverse("dashboard", query={"dashboard": "my-work"})
    rendered = client.get(dashboard)
    all_rows = {row.row.key: row for row in rendered.context["queues"]}
    assert set(all_rows) == audience_rows
    for key, row in all_rows.items():
        assert not row.failed, key
        for link in [row.url, *(part["url"] for part in row.parts if part["url"])]:
            assert client.get(link).status_code == 200, (role, key, link)

    for module, hidden in MODULE_LISTS.items():
        LabModule.objects.filter(key=module).update(is_enabled=False)
        visible = {row.row.key for row in client.get(dashboard).context["queues"]}
        assert visible == set(all_rows)
        assert client.get(all_rows["due"].url).status_code == 200
        for route in hidden:
            assert client.get(reverse(route)).status_code == 404, (role, route)
        LabModule.objects.filter(key=module).update(is_enabled=True)


def test_team_removal_and_emergency_open_do_not_enlarge_figures(client, staff, client_org):
    lead = staff("review-lead", "supervisor")
    worker = staff("review-assignee", "technical")
    worker.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="use_emergency_access")
    )
    normal_team = Team.objects.create(slug="review-desk", name="Review desk")
    limited_team = Team.objects.create(slug="review-privacy", name="Review privacy")
    TeamMembership.objects.create(team=normal_team, user=worker)
    membership = TeamMembership.objects.create(team=limited_team, user=worker)
    group = RequestCategory.objects.create(key="review-group", name="Review")
    now = timezone.now()
    public_day = now - timedelta(days=11)
    private_day = now - timedelta(days=25)

    def tickets(label, team, restricted, when):
        category = RequestCategory.objects.create(
            parent=group,
            key=label,
            name=label,
            default_team=team,
            is_restricted=restricted,
            is_complaint=True,
        )
        with happened_at(when):
            assigned = new_request(lead, category, assignee=worker, client=client_org)
            queued = new_request(lead, category, client=client_org)
            services.change_status(
                actor=lead,
                request=assigned,
                expected_revision=seen(assigned),
                status=Status.WAITING_CLIENT,
            )
            contact(lead, assigned, ContactDirection.FROM_CLIENT)
        return assigned, queued

    public, public_queue = tickets("review-general", normal_team, False, public_day)
    private, private_queue = tickets("review-limited", limited_team, True, private_day)
    for ticket, due in ((private, now - timedelta(days=1)), (public, now + timedelta(minutes=30))):
        RequestClock.objects.update_or_create(
            request=ticket,
            defaults={"first_response_minutes": 180, "first_response_due_at": due},
        )
    client.force_login(worker)

    def check_dashboard(member):
        rendered = client.get(reverse("dashboard"))
        assert rendered.status_code == 200
        rows = {row.row.key: row for row in rendered.context["queues"]}
        expected_oldest = private_day if member else public_day
        for key in DESK:
            row = rows[key]
            expected = {public_queue.pk} if key == "unassigned" else {public.pk}
            if member:
                expected.add(private_queue.pk if key == "unassigned" else private.pk)
            assert row.count == len(expected), key
            assert row.oldest_at == expected_oldest, key
            listed = client.get(row.url)
            assert {ticket.pk for ticket in listed.context["page_obj"]} == expected, key
        part_tickets = {"due_soon": {public.pk}, "overdue": {private.pk} if member else set()}
        parts = rows["my-open"].parts
        assert {part["key"] for part in parts} == set(part_tickets)
        for part in parts:
            expected = part_tickets[part["key"]]
            assert part["count"] == len(expected), part["key"]
            listed = client.get(part["url"])
            assert {ticket.pk for ticket in listed.context["page_obj"]} == expected

    check_dashboard(member=True)
    assert remove_member(actor=lead, membership=membership) == 1
    detail = reverse("desk:request-detail", args=[private.pk])
    assert client.get(detail).status_code == 404
    check_dashboard(member=False)
    emergency.start(
        actor=worker,
        ticket_id=private.pk,
        reason="other",
        explanation="The synthetic team asked for a handover.",
        kind=EmergencyKind.RESTRICTED_TICKET,
    )
    assert client.get(detail).status_code == 200
    check_dashboard(member=False)
