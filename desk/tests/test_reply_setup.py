"""Reply template setup over its normal staff page and dialog routes."""

import pytest
from django.urls import reverse

from core.models import AuditEvent
from desk.reply_templates import services
from desk.reply_templates.models import ReplyTemplate
from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db


def url(page, entry=None):
    return reverse(f"reply_templates:{page}", args=[entry.pk] if entry else [])


@pytest.fixture
def manager(make_user):
    return make_user("template_manager", "admin", first_name="Terry", last_name="Example")


@pytest.fixture
def entry(manager):
    return services.create(
        actor=manager, name="Pickup update", kind="reply", text="We will follow up shortly."
    )


def test_setup_requires_a_human_admin_with_all_regions(client, manager, entry, make_user, clinic):
    RegionPolicy.objects.update_or_create(pk=1, defaults={"is_enabled": True})
    RegionGrant.objects.create(user=manager, granted_by=manager)
    supervisor = make_user("template_supervisor", "supervisor")
    RegionGrant.objects.create(user=supervisor, granted_by=manager)
    portal = make_user("template_portal", client=clinic)
    local_admin = make_user("template_local_admin", "admin")
    addresses = [url("list"), url("create"), *(url(p, entry) for p in ("detail", "edit", "retire"))]

    assert client.get(url("list")).status_code == 302
    client.force_login(manager)
    assert [client.get(address).status_code for address in addresses] == [200] * 5
    for user in (supervisor, portal, local_admin):
        client.force_login(user)
        assert [client.get(address).status_code for address in addresses] == [403] * 5
        for address in (url("create"), url("edit", entry), url("retire", entry)):
            assert client.post(address, {"name": "Outside scope"}).status_code == 403
    assert ReplyTemplate.objects.count() == 1


def test_list_filters_and_sorting_include_retired_and_inactive_team(
    client, manager, entry, quality
):
    internal = services.create(
        actor=manager, name="Call summary", kind="note", text="Review the follow-up.", team=quality
    )
    retired = services.create(
        actor=manager, name="Another pickup update", kind="reply", text="Thanks for calling."
    )
    services.retire(
        actor=manager, template_id=retired.pk, expected_revision=1, reason="Replace the wording."
    )
    quality.is_active = False
    quality.save()
    client.force_login(manager)
    index = url("list")
    response = client.get(index, {"sort": "-name"})
    assert list(response.context["page_obj"]) == [entry, internal, retired]
    assert b"Quality (inactive)" in response.content
    assert list(client.get(index, {"status": "retired"}).context["page_obj"]) == [retired]
    assert list(client.get(index, {"kind": "note"}).context["page_obj"]) == [internal]
    assert list(client.get(index, {"q": "pickup"}).context["page_obj"]) == [entry, retired]
    assert b"These filters cannot be applied" in client.get(index, {"status": "other"}).content
    assert b"No reply templates match these filters" in client.get(index, {"q": "missing"}).content
    assert b"Inactive team" in client.get(url("detail", internal)).content
    form = client.get(url("edit", internal)).context["form"]
    assert form.initial["team"] == quality.pk
    response = client.post(
        url("edit", internal),
        {
            "name": internal.name,
            "kind": "note",
            "text": "Review the call again.",
            "team": quality.pk,
            "expected_revision": internal.revision,
            "reason": "Update the wording.",
        },
    )
    assert response.context["form"].errors["team"]


def test_preview_is_synthetic_plain_text_and_never_saves(client, manager):
    client.force_login(manager)
    create = url("create")
    data = {
        "name": "Pickup update",
        "kind": "reply",
        "text": "<b>Update</b> for {client_name}\n{ticket_number} at {laboratory_name}.",
    }
    response = client.post(create, {**data, "preview": "1"}, headers={"X-VR-Form": "1"})
    assert response.context["preview"] == (
        "<b>Update</b> for Example Clinic\nREQ-000123 at Example Laboratory."
    )
    assert b"&lt;b&gt;Update&lt;/b&gt; for Example Clinic" in response.content
    assert b"<b>Update</b>" not in response.content
    assert response.context["form"]["text"].value() == data["text"]
    assert not ReplyTemplate.objects.exists()
    invalid = client.post(create, {**data, "text": "Keep this attempt {client.phone}"})
    assert invalid.context["form"].errors["text"]
    assert invalid.context["form"]["text"].value() == "Keep this attempt {client.phone}"
    assert not ReplyTemplate.objects.exists()
    response = client.post(create, data)
    saved = ReplyTemplate.objects.get()
    assert response.url == url("detail", saved)
    assert saved.text == data["text"]
    assert saved.team is None

    response = client.post(
        url("edit", saved), {**data, "expected_revision": saved.revision, "preview": "1"}
    )
    assert "Example Clinic" in response.context["preview"]
    assert not response.context["form"].errors
    assert response.context["form"].fields["reason"].required
    assert AuditEvent.objects.filter(action__startswith="desk.reply_template_").count() == 1


def test_update_retire_and_stale_forms_keep_history_and_entered_values(client, manager, entry):
    client.force_login(manager)
    edit, retire, detail = (url(page, entry) for page in ("edit", "retire", "detail"))
    data = {
        "name": entry.name,
        "kind": "reply",
        "text": "We have an update for {ticket_number}.",
        "expected_revision": 1,
    }
    no_reason = client.post(edit, data)
    assert no_reason.context["form"].errors["reason"]
    assert no_reason.context["form"]["text"].value() == data["text"]
    assert client.post(edit, {**data, "reason": "Clarify the pickup status."}).url == detail
    pending = client.post(edit, {**data, "text": "Draft", "reason": "Another wording change."})
    assert pending.context["form"].non_field_errors()
    assert pending.context["form"]["text"].value() == "Draft"
    assert pending.context["form"]["expected_revision"].value() == "1"
    assert client.post(retire, {"expected_revision": 2}).context["form"].errors["reason"]
    reason = "The desk uses different wording now."
    pending = client.post(retire, {"expected_revision": 1, "reason": reason})
    assert pending.context["form"].non_field_errors()
    assert pending.context["form"]["reason"].value() == reason
    assert client.post(retire, {"expected_revision": 2, "reason": reason}).url == detail
    assert client.get(edit).status_code == client.get(retire).status_code == 404
    assert (
        client.post(retire, {"expected_revision": 3, "reason": "Retry"})
        .context["form"]
        .non_field_errors()
    )
    response = client.get(detail)
    entries = response.context["history"]
    assert [event.after["revision"] for event in entries] == [1, 2, 3]
    assert all(event.actor == manager for event in entries)
    assert entries[0].after["text"] == entry.text
    assert entries[1].after["text"] == data["text"]
    assert entries[2].reason == reason
    assert b"Retirement is permanent" in response.content
    assert b"We will follow up shortly." in response.content
    assert b"Terry Example" in response.content
    assert b"Clarify the pickup status." in response.content
    assert b"We have an update for {ticket_number}." in response.content
    assert b'aria-describedby="reply-template-retired"' in response.content
