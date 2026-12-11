"""The restored primary action and the settings button follow the roles of this visit."""

import pytest
from django.contrib.auth.models import Group
from django.test.html import parse_html
from django.urls import reverse

from clients.models import Client
from core.dashboard_settings import ACTION
from core.models import AuditEvent, DashboardSettings
from tests.test_review_my_work_round1_access import AUDIENCES, STAFF, sign_in, sign_in_redirect

pytestmark = pytest.mark.django_db

MANAGERS = {"admin", "account_manager", "client_services"}


def elements(node):
    for child in node.children:
        if not isinstance(child, str):
            yield child
            yield from elements(child)


def assert_actions(response, *, can_create, can_configure):
    assert response.status_code == 200
    tree = parse_html(response.content.decode())
    nodes = list(elements(tree))
    [header] = [
        node
        for node in nodes
        if "vr-page-actions" in dict(node.attributes).get("class", "").split()
    ]
    [definitions] = [
        node for node in nodes if dict(node.attributes).get("id") == "dashboard-definitions"
    ]
    new_url = reverse("clients:client-create")
    settings_url = reverse("dashboard-settings")
    header_links = {
        dict(node.attributes)["href"]: node for node in elements(header) if node.name == "a"
    }
    assert (new_url in header_links) == can_create
    assert (settings_url in header_links) == can_configure
    primaries = [
        url
        for url, link in header_links.items()
        if "btn-primary" in dict(link.attributes)["class"].split()
    ]
    assert primaries == ([new_url] if can_create else [])
    if can_create:
        assert "New organization" in header_links[new_url]
    if can_configure:
        assert "Dashboard settings" in header_links[settings_url]
    assert all(dict(node.attributes).get("href") != settings_url for node in elements(definitions))


@pytest.mark.parametrize("audience", AUDIENCES)
def test_new_organization_action_and_destination(client, staff, portal_user, client_org, audience):
    sign_in(client, audience, staff, portal_user, client_org)
    dashboard_url = reverse("dashboard")
    if audience in STAFF:
        assert_actions(
            client.get(dashboard_url, {"dashboard": "my-work"}),
            can_create=audience in MANAGERS,
            can_configure=audience == "admin",
        )
    url = reverse("clients:client-create")
    name = "Synthetic collection office"
    form = client.get(url)
    submitted = client.post(url, {"name": name, "is_active": "on"})
    created = Client.objects.filter(name=name)
    if audience in MANAGERS:
        assert form.status_code == 200
        assert form.context["page_title"] == "New client organization"
        assert submitted.status_code == 302
        assert submitted.url == reverse("clients:client-detail", args=[created.get().pk])
        rows = client.get(dashboard_url, {"dashboard": "my-work"}).context["queues"]
        no_contact = next(row for row in rows if row.row.key == "no-contact")
        assert {item.pk for item in client.get(no_contact.url).context["page_obj"]} == {
            client_org.pk,
            created.get().pk,
        }
        assert no_contact.count == 2
    elif audience in ("inactive", "anonymous"):
        sign_in_redirect(form)
        sign_in_redirect(submitted)
        assert not created.exists()
    else:
        assert form.status_code == submitted.status_code == 403
        assert not created.exists()


def test_two_roles_in_an_existing_session_control_each_action_independently(client, staff):
    user = staff("review-combined", "supervisor")
    manager, _ = Group.objects.get_or_create(name="account_manager")
    admin, _ = Group.objects.get_or_create(name="admin")
    user.groups.add(manager, admin)
    client.force_login(user)
    url = reverse("dashboard-settings")
    for removed, create, configure in (
        (None, True, True),
        (admin, True, False),
        (manager, False, False),
    ):
        if removed:
            user.groups.remove(removed)
        assert_actions(
            client.get(reverse("dashboard"), {"dashboard": "my-work"}),
            can_create=create,
            can_configure=configure,
        )
        assert_actions(client.get(reverse("dashboard")), can_create=False, can_configure=configure)
        opened = client.head(url)
        unchanged = client.post(
            url,
            {
                "expected_revision": "0",
                "complaint_days": "5",
                "waiting_on_client_days": "7",
                "reason": "Keep the laboratory's current interval.",
            },
        )
        if configure:
            assert opened.status_code == 200
            assert unchanged.status_code == 302 and unchanged.url == reverse("dashboard")
        else:
            assert opened.status_code == unchanged.status_code == 403
        assert not DashboardSettings.objects.exists()
        assert not AuditEvent.objects.filter(action=ACTION).exists()
