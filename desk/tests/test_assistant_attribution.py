"""The approved name stays with a ticket entry after the connection ends."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from assistants import base
from assistants.models import ActionReceipt, Connection, DeskAction, Disclosure
from clients.models import PortalAccess
from desk import services
from desk.models import EntryKind
from desk.visibility import with_assistant_names

from .test_contract import new_request, seen
from .test_record_export_history import report

pytestmark = pytest.mark.django_db


def attributed(entry, operation, name):
    grant = Connection.objects.create(
        user=entry.author,
        client_id="example-desk-assistant",
        client_name=name,
        redirect_uri="https://example.invalid/return",
        resource="https://example.invalid/mcp",
        tools=[operation],
        classes=[Disclosure.FACTS],
        expires_at=timezone.now() + timedelta(days=1),
    )
    ActionReceipt.objects.create(
        connection=grant,
        operation=operation,
        ticket=entry.request,
        revision=seen(entry),
        entry=entry,
        key_digest="a" * 64,
        request_digest="b" * 64,
    )
    base.end(grant, actor=entry.author, reason="Finished with this assistant.")


def test_assistant_credit_follows_entry_visibility_after_disconnection(
    client, rf, clinic_portal, clinic, agent, category, make_user, django_assert_num_queries
):
    PortalAccess.objects.create(user=clinic_portal, client=clinic, whole_organization=True)
    ticket = new_request(clinic_portal, category, first_entry_body="Can you collect the forms?")
    reply = services.add_entry(
        actor=clinic_portal,
        request=ticket,
        expected_revision=seen(ticket),
        kind=EntryKind.REPLY,
        body="Our office is on the first floor.",
    )
    note = services.add_entry(
        actor=agent,
        request=ticket,
        expected_revision=seen(ticket),
        kind=EntryKind.NOTE,
        body="Confirm the entrance with reception.",
    )
    attributed(reply, DeskAction.REPLY, "Example Reception")
    attributed(note, DeskAction.NOTE, "Example <Desk>")
    with django_assert_num_queries(1):
        names = [row.assistant_name for row in with_assistant_names(ticket.entries.all())]
    assert [name for name in names if name] == ["Example Reception", "Example <Desk>"]
    client.force_login(agent)
    staff = reverse("desk:request-detail", args=[ticket.pk])
    for document in (client.get(staff).content.decode(), report(rf, agent, ticket)):
        assert document.count("Via assistant Example Reception") == 1
        assert document.count("Via assistant Example &lt;Desk&gt;") == 1
        assert "Example <Desk>" not in document
        assert "example-desk-assistant" not in document and "a" * 64 not in document

    colleague = make_user("colleague", client=clinic)
    PortalAccess.objects.create(user=colleague, client=clinic, whole_organization=True)
    portal = reverse("portal:request-detail", args=[ticket.number])
    for reader in (clinic_portal, colleague):
        client.force_login(reader)
        page = client.get(portal).content.decode()
        assert page.count("Via assistant Example Reception") == 1
        assert "Example &lt;Desk&gt;" not in page and note.body not in page

    services.withdraw_reply(
        actor=make_user("lead", "supervisor"),
        entry=reply,
        expected_revision=seen(ticket),
        reason="Wrong entrance.",
    )
    page = client.get(portal).content.decode()
    assert reply.body not in page and "Example Reception" not in page
    assert "Via assistant Example Reception" in report(rf, agent, ticket)


def test_only_the_staff_assignment_event_identifies_the_assistant(
    client, rf, clinic_portal, agent, category, join
):
    ticket = new_request(clinic_portal, category)
    join(agent, ticket.team)
    ticket = services.take(actor=agent, request=ticket, expected_revision=seen(ticket))
    assigned = ticket.entries.get(event_action="assigned")
    attributed(assigned, DeskAction.TAKE, "Example Queue")
    client.force_login(agent)
    staff = reverse("desk:request-detail", args=[ticket.pk])
    assert client.get(staff).content.count(b"Via assistant Example Queue") == 1
    assert report(rf, agent, ticket).count("Via assistant Example Queue") == 1
    client.force_login(clinic_portal)
    page = client.get(reverse("portal:request-detail", args=[ticket.number]))
    assert page.status_code == 200 and b"Example Queue" not in page.content
