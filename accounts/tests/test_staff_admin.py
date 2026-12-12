"""Staff single sign-on from the account administration page."""

import pytest
from django.contrib.admin.models import LogEntry
from django.urls import reverse

from accounts import confirmation, staff_identities
from accounts.models import StaffIdentity
from core.models import AuditEvent

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db
ISSUER = "https://identity.example.invalid/lab"
SUBJECT = "  Case-Sensitive-92  "
REASON = "Checked the staff directory with the account holder."


@pytest.fixture(autouse=True)
def provider(settings):
    settings.PUBLIC_URL = "https://lab.example.invalid"
    settings.STAFF_OIDC_ISSUER = ISSUER
    settings.STAFF_OIDC_CLIENT_ID = "lab-ops"
    settings.STAFF_OIDC_CLIENT_SECRET = "synthetic-test-value"
    settings.STAFF_OIDC_TRUST_SECOND_FACTOR = False


@pytest.fixture
def owner(make_user, client):
    owner = make_user("owner", is_staff=True, is_superuser=True)
    client.force_login(owner)
    return owner


@pytest.fixture
def person(make_user):
    return make_user("technician", "technical", first_name="Lee", last_name="Example")


def account(user):
    return reverse("admin:accounts_user_change", args=[user.pk])


def edit(user):
    return reverse("admin:accounts_user_staff_identity", args=[user.pk])


def data(page):
    return {"drawn": page.context["form"].initial["drawn"], "reason": REASON}


@pytest.mark.confirmation
def test_link_and_remove_confirmed_without_showing_subject(owner, person, client, settings):
    change = client.get(account(person))
    assert edit(person) in change.content.decode()
    assert b"No link" in change.content
    page = client.get(edit(person))
    assert page.status_code == 200
    assert b"Lee Example" in page.content and ISSUER.encode() in page.content
    assert b"usual second-factor checks" in page.content
    assert settings.STAFF_OIDC_CLIENT_SECRET not in page.content.decode()
    assert b"Confirm it is you" in page.content and b"Link account" in page.content
    link = {**data(page), "subject": SUBJECT}
    refused = client.post(edit(person), link)
    assert confirmation.PASSWORD_FIELD in refused.context["form"].errors
    assert SUBJECT.strip() not in refused.content.decode()
    assert REASON in refused.content.decode()
    assert not StaffIdentity.objects.exists()
    marked = refused.wsgi_request.sensitive_post_parameters
    assert {"subject", "reason", confirmation.PASSWORD_FIELD} <= set(marked)

    linked = client.post(edit(person), {**link, confirmation.PASSWORD_FIELD: PASSWORD})
    assert linked.status_code == 302 and linked.url == account(person)
    identity = StaffIdentity.objects.get(user=person)
    assert (identity.issuer, identity.subject, identity.linked_by) == (ISSUER, SUBJECT, owner)
    change = client.get(linked.url)
    assert b"Linked" in change.content and SUBJECT.strip() not in change.content.decode()

    client.force_login(owner)  # A fresh session must confirm the removal too.
    page = client.get(edit(person))
    assert b"Remove link" in page.content and b"ends this account" in page.content
    assert "subject" not in page.context["form"].fields
    assert SUBJECT.strip() not in page.content.decode()
    refused = client.post(edit(person), data(page))
    assert confirmation.PASSWORD_FIELD in refused.context["form"].errors
    identity.refresh_from_db()
    assert identity.revoked_at is None
    removed = client.post(edit(person), {**data(page), confirmation.PASSWORD_FIELD: PASSWORD})
    assert removed.status_code == 302 and removed.url == account(person)
    identity.refresh_from_db()
    assert identity.revoked_by == owner
    history = client.get(reverse("admin:accounts_user_history", args=[person.pk]))
    assert b"Removed the staff single sign-on link" in history.content
    assert SUBJECT.strip() not in history.content.decode()
    assert SUBJECT.strip() not in str(list(AuditEvent.objects.values()))


def test_only_another_superuser_can_open_or_change(owner, person, client, make_user):
    owner.groups.set(person.groups.all())
    assert edit(owner) not in client.get(account(owner)).content.decode()
    assert client.get(edit(owner)).status_code == 403
    assert client.post(edit(owner), {}).status_code == 403
    page = client.get(edit(person))
    clerk = make_user("administrator", "admin", is_staff=True)
    client.force_login(clerk)
    assert client.get(edit(person)).status_code == 403
    refused = client.post(edit(person), {**data(page), "subject": SUBJECT})
    assert refused.status_code == 403
    assert refused.wsgi_request.sensitive_post_parameters == "__ALL__"
    assert not StaffIdentity.objects.exists()


def test_unavailable_link_is_not_offered(owner, person, client, settings, make_user):
    no_role = make_user("no-role", is_staff=True)
    assert edit(no_role) not in client.get(account(no_role)).content.decode()
    assert client.get(edit(no_role)).status_code == 403
    settings.STAFF_OIDC_CLIENT_SECRET = ""
    change = client.get(account(person))
    assert (
        edit(person) not in change.content.decode() and b"No provider configured." in change.content
    )
    assert client.get(edit(person)).status_code == 403


def test_removal_is_still_available_after_losing_eligibility_and_provider(
    owner, person, client, settings
):
    settings.STAFF_OIDC_TRUST_SECOND_FACTOR = True
    page = client.get(edit(person))
    assert b"skips its own second-factor check" in page.content
    assert client.post(edit(person), {**data(page), "subject": SUBJECT}).status_code == 302
    person.groups.clear()
    settings.STAFF_OIDC_ISSUER = ""
    assert edit(person) in client.get(account(person)).content.decode()
    page = client.get(edit(person))
    assert b"This link cannot be used to sign in now." in page.content
    assert ISSUER in page.content.decode()
    assert client.post(edit(person), data(page)).status_code == 302
    assert StaffIdentity.objects.get(user=person).revoked_by == owner


def test_stale_submissions_cannot_switch_accounts_provider_or_action(
    owner, person, client, settings, make_user
):
    other = make_user("other", "technical")
    link = {**data(client.get(edit(person))), "subject": SUBJECT}
    assert client.post(edit(other), link).url == account(other)
    settings.STAFF_OIDC_ISSUER = "https://other.example.invalid"
    assert client.post(edit(person), link).url == account(person)
    assert not StaffIdentity.objects.exists()
    settings.STAFF_OIDC_ISSUER = ISSUER
    assert client.post(edit(person), link).status_code == 302
    stale = client.post(edit(person), link, follow=True)
    assert staff_identities.CHANGED in stale.content.decode()
    assert StaffIdentity.objects.get(user=person).revoked_at is None


@pytest.mark.parametrize("reason", [" ", f"Identifier {SUBJECT}", "x" * 1001])
def test_refused_reasons_do_not_echo_the_subject(owner, person, client, reason):
    link = {**data(client.get(edit(person))), "subject": SUBJECT, "reason": reason}
    response = client.post(edit(person), link)
    assert response.status_code == 200 and response.context["form"].errors
    assert SUBJECT.strip() not in response.content.decode()
    assert not StaffIdentity.objects.exists() and not LogEntry.objects.exists()


def test_duplicate_subject_does_not_reveal_the_other_account(owner, person, client, make_user):
    other = make_user("different-technician", "technical")
    for user, expected in [(other, 302), (person, 200)]:
        link = {**data(client.get(edit(user))), "subject": SUBJECT}
        response = client.post(edit(user), link)
        assert response.status_code == expected
    assert response.context["form"].errors
    assert SUBJECT.strip() not in response.content.decode()
    assert other.username not in response.content.decode()
    assert StaffIdentity.objects.get().user == other
