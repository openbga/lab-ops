"""History and revocation are available even when a person can no longer connect."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from assistants.models import Activity, Connection, DeskAction
from tests.conftest import PASSWORD

pytestmark = pytest.mark.django_db


@pytest.fixture
def rows(request):
    def make(username, name, *actions):
        user = User.objects.create_user(username, f"{username}@example.invalid", PASSWORD)
        return Connection.objects.create(
            client_name=name,
            client_id=username,
            user=user,
            tools=["whoami", *actions],
            redirect_uri="https://reader.example/finish",
            resource="https://lab.example/mcp",
            approved_at=timezone.now() - timedelta(days=getattr(request, "param", 0)),
            expires_at=timezone.now() + timedelta(days=30),
        )

    return make("first", "Alpha reader"), make(
        "second",
        "Beta reader",
        DeskAction.NOTE,
        DeskAction.TAKE,
        DeskAction.LOG,
        "ticket_categories",
    )


def path(view, row):
    return reverse("assistants:" + view, args=(row.pk,))


def test_only_own_connections_and_ends_are_idempotent(client, rows):
    own, other = rows
    client.force_login(own.user)
    response = client.get(reverse("assistants:connections"))
    assert own.client_name in response.text and other.client_name not in response.text
    assert "<td>Read only</td>" in response.text
    assert client.get(reverse("assistants:all-connections")).status_code == 403
    assert client.get(path("end", other)).status_code == 403
    assert client.post(path("end", other), {"reason": "Example"}).status_code == 403
    assert client.post(path("disconnect", other)).status_code == 404
    assert client.get(path("disconnect", own)).status_code == 405
    for _ in range(2):
        assert client.post(path("disconnect", own)).url == reverse("assistants:connections")
    own.refresh_from_db()
    assert own.ended_at and own.ended_by == own.user
    event = Activity.objects.get()
    assert event.action == Activity.Action.ENDED and event.actor == event.account == own.user


@pytest.mark.confirmation
def test_admin_needs_both_confirmation_and_reason(client, rows):
    admin, other = rows
    admin.user.groups.add(Group.objects.get_or_create(name="admin")[0])
    client.force_login(admin.user)
    page = client.get(reverse("assistants:all-connections"), {"q": "second"})
    assert other.client_name in page.text and admin.client_name not in page.text
    url = path("end", other)
    confirmation = client.get(url)
    assert other.user.username in confirmation.text
    for action in (DeskAction.NOTE, DeskAction.TAKE, DeskAction.LOG):
        assert action.label in page.text and action.label in confirmation.text
    assert "ticket_categories" not in page.text and "ticket_categories" not in confirmation.text
    assert "Enter your password" in client.post(url, {"reason": "Review"}).text
    assert "This field is required" in client.post(url, {"confirm_password": PASSWORD}).text
    assert not Activity.objects.exists()
    assert client.post(url, {"reason": "Retiring this assistant"}).url == reverse(
        "assistants:all-connections"
    )
    other.refresh_from_db()
    assert other.ended_by == admin.user and other.end_reason == "Retiring this assistant"
    event = Activity.objects.get()
    assert event.actor == admin.user and event.account == other.user


@pytest.mark.parametrize("rows", [8], indirect=True)
def test_history_includes_early_idle_expiry(client, rows):
    own, _ = rows
    client.force_login(own.user)
    page = client.get(reverse("assistants:connections"))
    assert "Expired" in page.text and path("disconnect", own) not in page.text
    assert page.context["page_obj"][0].until == own.approved_at + timedelta(days=7)
