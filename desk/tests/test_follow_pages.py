"""Staff following and the note composer through their normal routes."""

from dataclasses import replace
from urllib.parse import urlencode

import pytest
from django.test import SimpleTestCase
from django.urls import reverse

from clients.models import PortalAccess
from core.lookups import LOOKUPS
from desk.follow_models import NoteMention, TicketFollow
from desk.lookups import MENTION_LOOKUP
from desk.models import Status

from .test_contract import new_request, set_status
from .test_pages import detail_url, messages_of, post_entry

pytestmark = pytest.mark.django_db


def follow_post(client, ticket, version, *, action="follow", queue=""):
    address = reverse("desk:request-follow", args=[ticket.pk])
    query = urlencode({"action": action, "list": queue})
    return client.post(f"{address}?{query}", {"expected_version": version})


def mention_lookup(client, ticket, viewer, **params):
    return client.get(
        reverse("lookup", args=[MENTION_LOOKUP]),
        {"ticket": ticket.pk, "viewer": viewer.pk, **params},
    )


def test_follow_controls_refresh_and_keep_the_open_queue(client, agent, category):
    ticket = new_request(agent, category)
    client.force_login(agent)
    queue = "view=all&q=sample&order=number"
    address = f"{detail_url(ticket)}?{urlencode({'list': queue})}"
    assert b"Follow ticket" in client.get(address).content
    assert client.get(reverse("desk:request-follow", args=[ticket.pk])).status_code == 405

    response = follow_post(client, ticket, 0, queue=queue)
    assert response.status_code == 302
    assert response["Location"] == address
    assert b"Unfollow ticket" in client.get(address).content
    response = follow_post(client, ticket, 1, action="unfollow", queue=queue)
    assert response["Location"] == address
    assert b"Follow ticket" in client.get(address).content
    assert TicketFollow.objects.get(ticket=ticket, user=agent).version == 2


def test_stale_unfollow_does_not_undo_a_new_follow(client, agent, category):
    ticket = new_request(agent, category)
    client.force_login(agent)
    follow_post(client, ticket, 0)
    follow_post(client, ticket, 1, action="unfollow")
    follow_post(client, ticket, 2)
    response = follow_post(client, ticket, 1, action="unfollow")

    page = client.get(response["Location"])
    assert b"Unfollow ticket" in page.content
    assert any("follow setting changed" in message for message in messages_of(page))


def test_unauthorized_readers_cannot_follow_or_open_the_picker(
    client, agent, privacy_category, make_user, clinic_portal
):
    ticket = new_request(agent, privacy_category)
    outsider = make_user("tickets_outside", "technical")
    for user, status in ((outsider, 404), (clinic_portal, 403)):
        client.force_login(user)
        assert follow_post(client, ticket, 0).status_code == status
        assert mention_lookup(client, ticket, user).status_code == status
    assert not TicketFollow.objects.exists()


def test_the_portal_conversation_shows_no_collaboration_controls(
    client, agent, category, clinic_portal
):
    ticket = new_request(agent, category, client=clinic_portal.client)
    PortalAccess.objects.create(
        user=clinic_portal, client=clinic_portal.client, whole_organization=True
    )
    client.force_login(clinic_portal)
    page = client.get(reverse("portal:request-detail", args=[ticket.number]))
    assert page.status_code == 200
    for label in (b"Follow ticket", b"Unfollow ticket", b"Mention colleagues"):
        assert label not in page.content


def test_picker_searches_and_pages_only_eligible_staff(
    client, agent, privacy_category, quality, make_user, join, monkeypatch
):
    ticket = new_request(agent, privacy_category)
    join(agent, quality)
    eli = make_user("synthetic_eli", "technical", first_name="Eli", last_name="Example")
    nina = make_user("synthetic_nina", "technical", first_name="Nina", last_name="Example")
    inactive = make_user("synthetic_inactive", "technical", is_active=False)
    make_user("synthetic_outside", "technical")
    for user in (eli, nina, inactive):
        join(user, quality)
    monkeypatch.setitem(LOOKUPS, MENTION_LOOKUP, replace(LOOKUPS[MENTION_LOOKUP], page_size=1))

    client.force_login(agent)
    assert mention_lookup(client, ticket, eli).status_code == 404  # a tab drawn for another user
    assert mention_lookup(client, ticket, agent, q="example SYnthetic").json() == {
        "results": [{"value": str(eli.pk), "text": "Eli Example (synthetic_eli)"}],
        "more": True,
    }
    assert mention_lookup(client, ticket, agent, q="synthetic", page=2).json() == {
        "results": [{"value": str(nina.pk), "text": "Nina Example (synthetic_nina)"}],
        "more": False,
    }
    assert mention_lookup(client, ticket, agent, q=agent.username).json()["results"] == []


@pytest.mark.parametrize("closed", [False, True])
def test_mention_retry_keeps_text_and_only_recipient_still_in_scope(
    client, agent, privacy_category, quality, make_user, join, closed
):
    ticket = new_request(agent, privacy_category)
    if closed:
        set_status(ticket, Status.CLOSED)
    join(agent, quality)
    selected = make_user("recipient_current", "technical")
    removed = make_user("recipient_removed", "technical")
    membership = join(selected, quality)
    join(removed, quality).delete()
    client.force_login(agent)
    message = "Please check the incoming courier schedule."
    response = post_entry(client, ticket, body=message, mentions=[selected.pk, removed.pk])
    assert response.status_code == 400
    page = response.content.decode()
    assert "can no longer be mentioned" in page
    assert message in page
    SimpleTestCase().assertInHTML(
        f'<option value="{selected.pk}" selected>recipient_current</option>',
        str(response.context["composer"]["mentions"]),
    )
    assert "recipient_removed" not in page
    assert not ticket.entries.filter(body=message).exists()

    retry = post_entry(client, ticket, body=message, mentions=[selected.pk])
    assert retry.status_code == 302
    assert NoteMention.objects.get(entry__request=ticket, entry__body=message).user == selected
    assert b"Mentioned recipient_current" in client.get(detail_url(ticket)).content
    membership.delete()
    assert b"Mentioned recipient_current" not in client.get(detail_url(ticket)).content
    assert NoteMention.objects.filter(entry__request=ticket, user=selected).exists()


@pytest.mark.parametrize("kind", ["reply", "contact"])
def test_forged_mentions_do_not_leave_an_entry(client, agent, category, make_user, kind):
    ticket = new_request(agent, category)
    recipient = make_user("forged_recipient", "client_services")
    client.force_login(agent)
    message = "Please check the courier schedule."
    response = post_entry(client, ticket, kind=kind, body=message, mentions=[recipient.pk])
    assert response.status_code == 400
    assert b"Choose Note to mention colleagues." in response.content
    assert recipient.username.encode() not in response.content
    assert not ticket.entries.filter(body=message).exists()
    assert not NoteMention.objects.exists()
