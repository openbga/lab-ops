"""The staff picker is a read, scoped anew when expanding the selected wording."""

import pytest
from django.urls import reverse

from core.models import AccessRecord, AuditEvent
from desk.models import EntryKind, Status
from desk.reply_templates import services
from jobs.models import Notice

from .test_contract import new_request, set_status

pytestmark = pytest.mark.django_db


@pytest.fixture
def manager(make_user):
    return make_user("manager", "admin")


def read(client, actor, ticket, kind="reply", **params):
    return client.get(
        reverse("desk:request-templates", args=[ticket.pk]),
        {"kind": kind, "expected_revision": ticket.revision, **params},
        headers={"X-VR-User": str(actor.pk)},
    )


def test_only_selected_text_leaves_the_server_and_no_entry_is_saved(
    client, manager, agent, category, clinic, quality, join
):
    ticket = new_request(agent, category, client=clinic)
    join(agent, quality)
    choice = services.create(
        actor=manager,
        kind="reply",
        team=quality,
        name="Receipt",
        text="For {client_name}\nReceived by {laboratory_name} ({ticket_number}).",
    )
    note = services.create(actor=manager, kind="note", name="Follow up", text="Call tomorrow.")
    client.force_login(agent)
    page = client.get(reverse("desk:request-detail", args=[ticket.pk]))
    assert b"data-vr-templates" in page.content
    assert note.text.encode() not in page.content
    assert choice.text.encode() not in page.content
    counts = [ticket.entries, AuditEvent.objects, AccessRecord.objects, Notice.objects]
    before = [rows.count() for rows in counts]
    listed = read(client, agent, ticket)
    assert "no-store" in listed["Cache-Control"]
    assert listed.json() == {
        "templates": [
            {"id": str(choice.pk), "name": "Receipt", "team": quality.name, "revision": 1}
        ]
    }
    picked = read(client, agent, ticket, template=choice.pk, revision=1)
    assert "no-store" in picked["Cache-Control"]
    assert picked.json() == {
        "text": f"For {clinic.name}\nReceived by {ticket.laboratory.name} ({ticket.number})."
    }
    assert read(client, agent, ticket, template=note.pk, revision=1).status_code == 404
    assert [rows.count() for rows in counts] == before
    revision = ticket.revision
    ticket.refresh_from_db()
    assert ticket.revision == revision


def test_choice_must_still_be_available_and_unchanged(
    client, manager, agent, category, quality, join
):
    ticket = new_request(agent, category)
    member = join(agent, quality)
    choice = services.create(
        actor=manager, kind="note", name="Review", team=quality, text="Check the request."
    )
    client.force_login(agent)
    listed = read(client, agent, ticket, "note").json()["templates"][0]

    def select(revision=listed["revision"]):
        return read(client, agent, ticket, "note", template=listed["id"], revision=revision)

    member.delete()
    assert select().status_code == 404
    join(agent, quality)
    changed = services.update(
        actor=manager,
        template_id=choice.pk,
        expected_revision=choice.revision,
        kind="note",
        name=choice.name,
        team=quality,
        text="Confirm the address.",
        reason="Clarify the follow-up.",
    )
    assert select().status_code == 404
    assert select(changed.revision).json() == {"text": changed.text}
    services.retire(
        actor=manager, template_id=choice.pk, expected_revision=changed.revision, reason="Obsolete."
    )
    assert select(changed.revision).status_code == 404


def test_only_ordinary_ticket_readers_and_the_same_account(
    client, manager, agent, clinic_portal, privacy_category
):
    ticket = new_request(manager, privacy_category)
    choice = services.create(actor=manager, kind="reply", name="Receipt", text="Thank you.")
    client.force_login(manager)
    assert read(client, agent, ticket).status_code == 403
    for actor, status in ((clinic_portal, 403), (agent, 404)):
        client.force_login(actor)
        assert read(client, actor, ticket).status_code == status
        assert read(client, actor, ticket, template=choice.pk, revision=1).status_code == status


def test_kind_ticket_revision_and_selected_version_are_checked(client, manager, agent, category):
    ticket = new_request(agent, category)
    client.force_login(agent)
    url = reverse("desk:request-templates", args=[ticket.pk])
    assert client.post(url).status_code == 405
    for invalid in (
        {"kind": "contact"},
        {"expected_revision": ticket.revision + 1},
        {"template": 1},
        {"template": "9" * 100, "revision": 1},
        {"revision": "bad"},
    ):
        assert read(client, agent, ticket, **invalid).status_code == 400
    set_status(ticket, Status.CLOSED)
    assert read(client, agent, ticket).status_code == 400
    assert read(client, agent, ticket, EntryKind.NOTE).json() == {"templates": []}
