"""Reusable change wording stays editable and past decisions keep their original wording."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.test import Client
from django.urls import reverse

from core import history, signing_policy
from core.change_reasons import reason_field, save_reason
from core.models import AuditEvent, ChangeReason, LabModule, RecordRevision

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(staff):
    return staff("wording_admin", "admin")


def test_saved_reasons_may_be_retired_but_not_deleted():
    wording = ChangeReason.objects.create(text="Corrected a date.", active=False)
    with pytest.raises(DatabaseError), transaction.atomic():
        ChangeReason.objects.filter(pk=wording.pk).delete()
    assert ChangeReason.objects.filter(pk=wording.pk, active=False).exists()


def test_admin_can_offer_change_and_retire_wording(client, admin):
    client.force_login(admin)
    url = reverse("change-reason-list")
    form = reverse("change-reason-create")
    security = client.get(reverse("security-settings"))
    assert url in security.content.decode()
    assert "No saved reasons yet" in client.get(url).content.decode()
    assert 'name="reason"' not in client.get(form).content.decode()
    original = "Clarified the scope of the review."
    assert client.post(form, {"text": "  " + original, "active": ""}).url == url
    row = ChangeReason.objects.get()
    assert row.active and row.text == original
    edit = reverse("change-reason-edit", args=(row.pk,))
    page = client.get(url, {"q": "scope", "active": "yes"}).content.decode()
    assert original in page and edit in page
    assert original not in client.get(url, {"active": "no"}).content.decode()
    policy = signing_policy.policy()
    signing_policy.save_policy(
        actor=admin,
        new={**signing_policy.values(policy), "failure_limit": 4},
        expected_revision=0,
        reason=row,
    )
    policy_history = reverse("record_history:detail", args=("signing-policy", 1))
    assert policy_history in client.get(reverse("security-settings")).content.decode()
    assert original in client.get(policy_history).content.decode()
    picker = reverse("signing-policy-edit")
    assert "Insert a saved reason" in client.get(picker).content.decode()
    data = {"text": "Corrected the scope.", "expected_revision": 1}
    invalid = client.post(edit, data)
    assert invalid.context["form"].has_error("reason")
    assert data["text"] in invalid.content.decode()
    data["reason"] = "Replaced the old terminology."
    assert client.post(edit, data).url == url
    row.refresh_from_db()
    assert not row.active and row.revision == 2
    assert "Insert a saved reason" not in client.get(picker).content.decode()
    assert data["text"] in client.get(url, {"active": "no"}).content.decode()
    saved = history.read_history(admin, "change-reason", row.pk)
    assert saved.entries[-1].reason == data["reason"]
    assert ("Wording", original, row.text) in [
        (c.field, c.before, c.after) for c in saved.entries[-1].changes
    ]
    assert history.read_history(admin, "signing-policy", 1).entries[-1].reason == original
    assert AuditEvent.objects.get(action=signing_policy.ACTION).reason == original
    with pytest.raises(ValidationError, match="active reason"):
        signing_policy.save_policy(
            actor=admin,
            new={**signing_policy.values(policy), "failure_limit": 3},
            expected_revision=1,
            reason=row,
        )
    assert client.post(edit, {**data, "active": "on", "expected_revision": 2}).url == url
    assert "Insert a saved reason" in client.get(picker).content.decode()


def test_duplicates_and_stale_edits_do_not_write_or_clear_input(client, admin):
    client.force_login(admin)
    row = save_reason(actor=admin, text="Clarified a schedule.")
    other = save_reason(actor=admin, text="Added an explanation.")
    edit = reverse("change-reason-edit", args=(row.pk,))
    form = {"active": "on", "expected_revision": 1, "reason": "Correct wording."}
    assert client.post(edit, {**form, "text": other.text}).context["form"].has_error("text")
    save_reason(
        actor=admin, text="A newer change.", entry_id=row.pk, expected_revision=1, reason="Updated."
    )
    stale = client.post(edit, {**form, "text": "Not saved."})
    assert "Reload it before editing" in stale.content.decode()
    assert "Not saved." in stale.content.decode()
    row.refresh_from_db()
    assert row.text == "A newer change."
    assert RecordRevision.objects.filter(family="change-reason", record_id=row.pk).count() == 2


def test_reusable_text_is_escaped_and_an_edited_reason_can_be_typed(client, admin):
    client.force_login(admin)
    save_reason(actor=admin, text='<b>Example</b> & "more"')
    page = client.get(reverse("signing-policy-edit")).content.decode()
    assert "<b>Example</b>" not in page and "&lt;b&gt;Example&lt;/b&gt;" in page
    assert reason_field().clean("Review\r\n  corrected\rtext ") == "Review\n  corrected\ntext"


@pytest.mark.parametrize("text", ["", "   ", "first\nsecond", "z" * 201])
def test_invalid_wording_is_refused_by_the_service(admin, text):
    with pytest.raises(ValidationError):
        save_reason(actor=admin, text=text)
    assert not ChangeReason.objects.exists()


def test_admin_role_is_rechecked_for_edits_and_history(client, admin, staff):
    row = save_reason(actor=admin, text="Corrected a transcription.")
    reader = staff("wording_reader", "supervisor")
    client.force_login(reader)
    for name, args in [
        ("change-reason-list", ()),
        ("change-reason-create", ()),
        ("change-reason-edit", (row.pk,)),
        ("record_history:detail", ("change-reason", row.pk)),
    ]:
        assert client.get(reverse(name, args=args)).status_code == 403
    assert client.post(reverse("change-reason-create"), {"text": "New"}).status_code == 403
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        save_reason(
            actor=admin, text="Change", entry_id=row.pk, expected_revision=1, reason="Edited"
        )
    assert ChangeReason.objects.get().text == row.text


@pytest.mark.parametrize("family", ["nc", "programme", "document", "eval"])
def test_shared_routes_hide_each_switched_off_module_before_redirect_or_csrf(family):
    browser = Client(enforce_csrf_checks=True)
    for name in ("detail", "print", "csv"):
        path = reverse("record_history:" + name, args=[family, 1])
        for url in (path, path.rstrip("/")):
            assert browser.get(url).status_code == 404
            assert browser.post(url).status_code == 404
    LabModule.objects.create(key=history.owner_module(family), is_enabled=True, revision=1)
    response = browser.get(reverse("record_history:detail", args=[family, 1]))
    assert response.status_code == 302
    assert "no-store" in response["Cache-Control"]
