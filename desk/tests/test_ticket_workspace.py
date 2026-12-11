"""The pane reads the ticket page through its usual scope, revision and access record."""

import pytest
from django.urls import reverse

from core.models import AccessKind, AccessRecord
from desk import services
from desk.models import EntryKind

from .test_contract import new_request

pytestmark = pytest.mark.django_db
PANE = {"X-VR-Ticket-Pane": "1"}


def test_split_is_an_account_setting_and_the_address_opens_nothing_by_itself(
    client, agent, make_user, category
):
    ticket = new_request(agent, category)
    client.force_login(agent)
    queue = reverse("desk:request-list")
    assert b'"desk.split": true' not in client.get(queue).content
    for value, expected in (("on", 400), (1, 400), (True, 204)):
        response = client.post(
            reverse("preference"),
            {"key": "desk.split", "value": value},
            content_type="application/json",
        )
        assert response.status_code == expected
    page = client.get(queue, {"view": "all", "sort": "number", "ticket": ticket.pk})
    assert b'"desk.split": true' in page.content
    assert page.context["list_query"] == "view=all&sort=number&order=number"
    assert page.context["chosen_query"] == "view=all&sort=number"
    assert not AccessRecord.objects.exists()
    client.force_login(make_user("another", "client_services"))
    assert b'"desk.split": true' not in client.get(queue).content


def test_only_the_authorized_read_draws_the_pane(
    client, agent, make_user, clinic_portal, privacy_category
):
    supervisor = make_user("reader", "supervisor")
    ticket = new_request(supervisor, privacy_category)
    url = reverse("desk:request-detail", args=[ticket.pk])
    for user, status in ((agent, 404), (clinic_portal, 403)):
        client.force_login(user)
        refused = client.get(url, headers=PANE)
        assert refused.status_code == status
        assert ticket.number.encode() not in refused.content
    assert not AccessRecord.objects.exists()
    client.force_login(supervisor)
    page = client.get(url, headers=PANE)
    assert page.status_code == 200
    assert "no-store" in page["Cache-Control"]
    assert "frame-ancestors 'none'" in page["Content-Security-Policy"]
    record = AccessRecord.objects.get()
    assert (record.kind, record.ticket_id, record.account) == (
        AccessKind.TICKET,
        ticket.pk,
        supervisor,
    )
    html = page.content.decode()
    assert html.index('id="composer"') < html.index('id="conversation-heading"')
    assert page.context["composer"]["expected_revision"].value() == ticket.revision
    full_page = client.get(url).content.decode()
    assert full_page.index('id="conversation-heading"') < full_page.index('id="composer"')


def test_later_dialog_still_posts_the_revision_that_the_pane_showed(
    client, agent, make_user, category
):
    ticket = new_request(agent, category)
    seen = ticket.revision
    services.add_entry(
        actor=make_user("editor", "supervisor"),
        request=ticket,
        kind=EntryKind.NOTE,
        body="Already called.",
        expected_revision=seen,
    )
    client.force_login(agent)
    url = reverse("desk:request-status", args=[ticket.pk])
    headers = {"X-VR-Form": "1", "X-VR-Ticket-Revision": str(seen)}
    form = client.get(url, headers=headers).context["form"]
    assert form["expected_revision"].value() == seen
    refused = client.post(
        url,
        {"expected_revision": seen, "status": "resolved", "summary": "Left a message."},
        headers={**headers, "X-VR-Ticket-Revision": str(seen + 1)},
    )
    assert services.STALE in refused.context["form"].non_field_errors()
    assert refused.context["form"]["summary"].value() == "Left a message."
    ticket.refresh_from_db()
    assert ticket.status == "open"
