"""Authorization, confirmation and change history for the signing policy in Security settings."""

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from accounts import confirmation
from accounts.models import User
from clients.models import Client
from core import signing_policy
from core.models import AuditEvent, SigningPolicy

pytestmark = pytest.mark.django_db
PASSWORD = "synthetic-signing-passphrase-369!"


@pytest.fixture
def administrator():
    user = User.objects.create_user(
        "signing-policy-admin", "signing-policy-admin@example.invalid", PASSWORD
    )
    user.groups.add(Group.objects.get_or_create(name="admin")[0])
    return user


def edit_url():
    return reverse("signing-policy-edit")


def security_url():
    return reverse("security-settings")


def post_data(**changes):
    return {
        "expected_revision": 0,
        "require_totp": "on",
        "failure_limit": 3,
        "refusal_minutes": 40,
        "independent_kinds": ["document_approval", "eval_release"],
        "reason": "Apply the revised laboratory signing procedure.",
    } | changes


@pytest.mark.parametrize("audience", ["supervisor", "superuser", "portal", "anonymous"])
def test_both_signing_policy_routes_require_the_laboratory_admin_role(client, staff, audience):
    if audience == "supervisor":
        client.force_login(staff("signing-policy-supervisor", "supervisor"))
    elif audience != "anonymous":
        user = User.objects.create_user(
            f"signing-policy-{audience}",
            is_staff=True,
            is_superuser=True,
            client=Client.objects.create(name="Example Clinic") if audience == "portal" else None,
        )
        if audience == "portal":
            user.groups.add(Group.objects.get_or_create(name="admin")[0])
        client.force_login(user)

    expected = 302 if audience == "anonymous" else 403
    assert client.get(security_url()).status_code == expected
    assert client.get(edit_url()).status_code == expected
    assert client.post(edit_url(), post_data()).status_code == expected
    assert not SigningPolicy.objects.exists()
    assert not AuditEvent.objects.filter(action=signing_policy.ACTION).exists()


def test_default_policy_and_edit_choices(client, administrator):
    client.force_login(administrator)
    response = client.get(security_url())
    assert response.status_code == 200
    assert b'id="signing-policy-heading"' in response.content
    assert f'href="{edit_url()}"'.encode() in response.content
    assert response.context["signing_policy_rows"] == {
        "Require an authenticator code at signing": "No",
        "Failed attempts before a pause": "5",
        "Signing pause": "15 minutes",
        "Require an independent signer for": ", ".join(
            label
            for kind, label in signing_policy.KIND_LABELS.items()
            if kind in signing_policy.DEFAULT_INDEPENDENT
        ),
    }

    edit = client.get(edit_url())
    assert edit.status_code == 200
    form = edit.context["form"]
    assert form["expected_revision"].value() == 0
    assert set(form["independent_kinds"].value()) == set(signing_policy.DEFAULT_INDEPENDENT)
    choices = dict(form.fields["independent_kinds"].choices)
    assert choices == signing_policy.INDEPENDENCE_CHOICES
    assert choices["checklist_run"] == "Checklist run"
    assert "checklist_run" not in form["independent_kinds"].value()
    assert choices["change_approval"] == "Change approval"
    assert "change_approval" not in form["independent_kinds"].value()
    assert set(signing_policy.KIND_LABELS) - choices.keys() == {
        "audit_review",
        "access_review",
        "proficiency_analyst",
        "proficiency_director",
        "staff_declaration",
    }


@pytest.mark.confirmation
def test_edit_requires_confirmation_and_records_who_changed_what_and_why(client, administrator):
    client.force_login(administrator)
    edit = client.get(edit_url())
    assert f'name="{confirmation.PASSWORD_FIELD}"'.encode() in edit.content

    rejected = client.post(edit_url(), post_data())
    assert rejected.status_code == 200
    assert "Enter your password to save this change." in rejected.content.decode()
    assert not SigningPolicy.objects.exists()

    wrong = "wrong-synthetic-passphrase-906!"
    rejected = client.post(edit_url(), post_data(**{confirmation.PASSWORD_FIELD: wrong}))
    assert "Incorrect password." in rejected.content.decode()
    assert wrong not in rejected.content.decode()
    assert rejected.context["form"]["refusal_minutes"].value() == "40"
    assert not SigningPolicy.objects.exists()

    saved = client.post(edit_url(), post_data(**{confirmation.PASSWORD_FIELD: PASSWORD}))
    assert saved.status_code == 302 and saved.url == security_url()
    policy = signing_policy.policy()
    assert policy.revision == 1 and policy.require_totp
    assert policy.failure_limit == 3 and policy.refusal_minutes == 40
    assert policy.independent_kinds == ["document_approval", "eval_release"]
    event = AuditEvent.objects.get(action=signing_policy.ACTION)
    assert event.actor == administrator
    assert event.before["revision"] == 0 and event.after["revision"] == 1
    assert event.before["failure_limit"] == 5 and event.after["failure_limit"] == 3
    assert event.reason == post_data()["reason"]
    assert PASSWORD not in str([event.before, event.after, event.reason])

    page = client.get(security_url()).content.decode()
    assert "Signing policy saved." in page
    assert "Failed attempts before a pause changed from 5 to 3." in page
    assert "Signing pause changed from 15 minutes to 40 minutes." in page
    assert post_data()["reason"] in page
    assert administrator.username in page

    same_values = client.post(edit_url(), post_data(expected_revision=1, reason="Repeat."))
    assert same_values.status_code == 302
    assert AuditEvent.objects.filter(action=signing_policy.ACTION).count() == 1


def test_stale_form_keeps_entries_and_cannot_overwrite_new_policy(client, administrator):
    client.force_login(administrator)
    first_edit = client.get(edit_url())
    revision = first_edit.context["form"]["expected_revision"].value()
    assert client.post(edit_url(), post_data(expected_revision=revision)).status_code == 302

    stale = client.post(
        edit_url(),
        post_data(expected_revision=revision, failure_limit=6, reason="Keep this new reason."),
    )
    assert stale.status_code == 200
    form = stale.context["form"]
    assert "changed after you opened this form" in str(form.non_field_errors())
    assert form["expected_revision"].value() == str(revision)
    assert form["failure_limit"].value() == "6"
    assert form["reason"].value() == "Keep this new reason."
    assert signing_policy.policy().failure_limit == 3
    assert AuditEvent.objects.filter(action=signing_policy.ACTION).count() == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("reason", " "),
        ("failure_limit", 101),
        ("refusal_minutes", 0),
        ("independent_kinds", ["unlisted_step"]),
        ("expected_revision", ""),
    ],
)
def test_policy_rejects_invalid_input(client, administrator, field, value):
    client.force_login(administrator)
    response = client.post(edit_url(), post_data(**{field: value}))
    assert response.status_code == 200
    assert field in response.context["form"].errors
    assert not SigningPolicy.objects.exists()


def test_clearing_independence_requires_reason_and_is_shown_in_history(client, administrator):
    client.force_login(administrator)
    data = post_data(independent_kinds=[], reason="")
    refused = client.post(edit_url(), data)
    assert refused.status_code == 200
    assert "reason" in refused.context["form"].errors
    assert not SigningPolicy.objects.exists()

    saved = client.post(edit_url(), data | {"reason": "Record signers under the new procedure."})
    assert saved.status_code == 302
    assert signing_policy.policy().independent_kinds == []
    event = AuditEvent.objects.get(action=signing_policy.ACTION)
    assert set(event.before["independent_kinds"]) == set(signing_policy.DEFAULT_INDEPENDENT)
    assert event.after["independent_kinds"] == []
    page = client.get(security_url())
    assert (
        page.context["signing_policy_rows"]["Require an independent signer for"] == "None selected"
    )
    assert "to None selected." in page.context["history"][0].detail
