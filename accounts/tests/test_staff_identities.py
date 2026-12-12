"""Staff provider links, authorization, stale edits and retained account history."""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models.functions import Now

from accounts import oidc
from accounts import staff_identities as links
from accounts.models import (
    AccountSession,
    SignInEvent,
    SignInFactor,
    StaffIdentity,
    User,
)
from clients.models import Client
from core.models import AuditEvent
from jobs.models import JobSettings

pytestmark = pytest.mark.django_db

ISSUER = "https://identity.example.invalid/staff"
SUBJECT = " Account-38 "
REASON = "Confirmed the account with the staff directory."


@pytest.fixture(autouse=True)
def provider(settings):
    settings.STAFF_OIDC_ISSUER = ISSUER
    settings.STAFF_OIDC_CLIENT_ID = "staff-test"
    settings.STAFF_OIDC_CLIENT_SECRET = "synthetic"
    settings.STAFF_OIDC_TRUST_SECOND_FACTOR = False
    settings.PUBLIC_URL = "https://lab.example.invalid"


@pytest.fixture
def owner(make_user):
    return make_user("owner", is_superuser=True, is_staff=True)


@pytest.fixture
def staff(make_user):
    return make_user("technical-staff", "technical")


def edit(owner, staff, reason=REASON):
    return dict(
        actor=owner,
        account_id=staff.pk,
        reason=reason,
        drawn=links.drawn_state(staff, links.active(staff), oidc.provider()),
    )


def test_matching_and_history_use_exact_identity(owner, staff, make_user):
    other = make_user("supervisor", "supervisor")
    identity = links.link(subject=SUBJECT, **edit(owner, staff))
    assert identity.linked_by == owner and identity.linked_at
    assert links.find(ISSUER, SUBJECT).user == staff
    assert links.current(staff, identity.pk, ISSUER)
    assert not links.current(other, identity.pk, ISSUER)
    assert not links.current(staff, identity.pk, ISSUER + "/")
    assert links.find(ISSUER + "/", SUBJECT) is None
    assert links.find(ISSUER.upper(), SUBJECT) is None
    assert links.find(ISSUER, SUBJECT.strip()) is None
    assert links.find(ISSUER, SUBJECT.lower()) is None
    assert links.find(ISSUER, staff.email) is None
    assert SUBJECT not in str(identity)
    event = AuditEvent.objects.get(action=links.LINKED)
    assert event.actor == owner and event.object_id == str(staff.pk)
    assert event.reason == REASON and event.before == {}
    assert event.after == {"identity": identity.pk}
    with pytest.raises(ValidationError, match="already linked"):
        links.link(subject=SUBJECT, **edit(owner, other))
    with pytest.raises(ValidationError):
        links.link(subject="different", **edit(owner, staff))
    assert links.link(subject=SUBJECT.lower(), **edit(owner, other)).user == other


@pytest.mark.parametrize("subject", ["", "   ", "é", "line\nbreak", "x" * 256, "a\x00b"])
def test_invalid_subject_never_used(owner, staff, subject):
    with pytest.raises(ValidationError, match="exact subject"):
        links.link(subject=subject, **edit(owner, staff))
    assert links.find(ISSUER, subject) is None
    assert not StaffIdentity.objects.exists()


@pytest.mark.parametrize("reason", ["  ", "x" * 1001, f"Reviewed{SUBJECT}today."])
def test_both_changes_require_reason_without_subject(owner, staff, reason):
    with pytest.raises(ValidationError, match="reason"):
        links.link(subject=SUBJECT, **edit(owner, staff, reason))
    identity = links.link(subject=SUBJECT, **edit(owner, staff))
    with pytest.raises(ValidationError, match="reason"):
        links.unlink(**edit(owner, staff, reason))
    assert links.active(staff) == identity
    assert not AuditEvent.objects.filter(reason=reason).exists()


def test_short_subject_does_not_prevent_ordinary_reasons(owner, staff):
    links.link(subject="a", **edit(owner, staff, "Staff onboarding"))
    with pytest.raises(ValidationError, match="reason"):
        links.unlink(**edit(owner, staff, 'Removed "a".'))
    links.unlink(**edit(owner, staff, "Staff departure"))


def test_rechecks_administrator_and_refuses_self(owner, staff, make_user):
    operator = make_user("operator", "admin", is_staff=True)
    with pytest.raises(PermissionDenied):
        links.link(subject=SUBJECT, **edit(operator, staff))
    with pytest.raises(PermissionDenied):
        links.link(subject=SUBJECT, **edit(owner, owner))
    identity = links.link(subject=SUBJECT, **edit(owner, staff))
    change = edit(owner, staff)
    User.objects.filter(pk=owner.pk).update(is_superuser=False)
    with pytest.raises(PermissionDenied):
        links.unlink(**change)
    assert links.active(staff) == identity


def test_portal_account_cannot_use_staff_sign_in_even_with_role(owner, make_user):
    portal = make_user("portal", "admin", client=Client.objects.create(name="Example client"))
    with pytest.raises(ValidationError):
        links.link(subject=SUBJECT, **edit(owner, portal))
    identity = StaffIdentity.objects.create(
        user=portal, issuer=ISSUER, subject=SUBJECT, linked_by=owner
    )
    assert links.find(ISSUER, SUBJECT) is None
    assert not links.current(portal, identity.pk, ISSUER)


@pytest.mark.parametrize("kind", ["inactive", "shared", "jobs", "roleless", "machine"])
def test_only_active_human_staff_can_use_a_link(owner, staff, kind):
    identity = links.link(subject=SUBJECT, **edit(owner, staff))
    account = User.objects.filter(pk=staff.pk)
    if kind == "inactive":
        account.update(is_active=False)
    elif kind == "shared":
        account.update(credentials_locked=True)
    elif kind == "jobs":
        JobSettings.objects.update_or_create(pk=1, defaults={"system_account": staff})
    elif kind == "roleless":
        staff.groups.clear()
        account.update(is_superuser=True, is_staff=True)
    else:
        account.update(is_active=False, is_machine=True, password="!")
    assert not links.current(staff, identity.pk, ISSUER)
    assert links.find(ISSUER, SUBJECT) is None
    staff.refresh_from_db()
    links.unlink(**edit(owner, staff))
    with pytest.raises(ValidationError):
        links.link(subject=SUBJECT, **edit(owner, staff))


def test_stale_page_cannot_reinstate_or_remove_a_replacement(owner, staff, settings):
    initial = edit(owner, staff)
    settings.STAFF_OIDC_TRUST_SECOND_FACTOR = True
    with pytest.raises(ValidationError, match="changed"):
        links.link(subject=SUBJECT, **initial)
    settings.STAFF_OIDC_TRUST_SECOND_FACTOR = False
    original = links.link(subject=SUBJECT, **initial)
    remove = edit(owner, staff)
    links.unlink(**remove)
    with pytest.raises(ValidationError, match="changed"):
        links.link(subject=SUBJECT, **initial)
    replacement = links.link(subject=SUBJECT, **edit(owner, staff))
    with pytest.raises(ValidationError, match="changed"):
        links.unlink(**remove)
    assert links.current(staff, replacement.pk, ISSUER)
    assert not links.current(staff, original.pk, ISSUER)


def test_removal_with_provider_off_closes_only_this_staff_members_provider_sessions(
    owner, staff, settings
):
    identity = links.link(subject=SUBJECT, **edit(owner, staff))
    provider_sessions = [
        AccountSession.objects.create(user=staff, factor=factor).pk
        for factor in (
            SignInFactor.OIDC,
            SignInFactor.OIDC_AUTHENTICATOR,
            SignInFactor.OIDC_RECOVERY_CODE,
            SignInFactor.OIDC_WEBAUTHN,
            SignInFactor.OIDC_TRUSTED,
        )
    ]
    local = AccountSession.objects.create(user=staff, factor=SignInFactor.PASSWORD_AUTHENTICATOR)
    another = AccountSession.objects.create(user=owner, factor=SignInFactor.OIDC)
    settings.STAFF_OIDC_ISSUER = ""
    removed = links.unlink(**edit(owner, staff))
    assert removed == identity and removed.revoked_by == owner and removed.revoked_at
    assert not links.active(staff)
    assert set(AccountSession.objects.filter(ended_at=None)) == {local, another}
    endings = SignInEvent.objects.filter(
        user=staff, kind=SignInEvent.Kind.SIGNED_OUT, ending=AccountSession.Ending.IDENTITY
    )
    assert sorted(endings.values_list("session", flat=True)) == sorted(provider_sessions)
    event = AuditEvent.objects.get(action=links.REMOVED)
    assert event.actor == owner and event.object_id == str(staff.pk)
    assert event.before == {"identity": identity.pk}
    assert event.after == {"count": len(provider_sessions)} and event.reason == REASON
    with pytest.raises(ValidationError):
        links.link(subject=SUBJECT, **edit(owner, staff))


def test_failed_audit_rolls_back_link_and_session_changes(owner, staff, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("No audit")

    with monkeypatch.context() as patch:
        patch.setattr(links, "record_event", fail)
        with pytest.raises(RuntimeError, match="No audit"):
            links.link(subject=SUBJECT, **edit(owner, staff))
    assert not StaffIdentity.objects.exists()
    identity = links.link(subject=SUBJECT, **edit(owner, staff))
    session = AccountSession.objects.create(user=staff, factor=SignInFactor.OIDC)
    monkeypatch.setattr(links, "record_event", fail)
    with pytest.raises(RuntimeError, match="No audit"):
        links.unlink(**edit(owner, staff))
    session.refresh_from_db()
    assert session.ended_at is None and links.active(staff) == identity
    assert not SignInEvent.objects.filter(kind=SignInEvent.Kind.SIGNED_OUT).exists()


def test_database_protects_link_history_even_after_removal(owner, staff, make_user):
    other = make_user("other", "technical")
    identity = links.link(subject=SUBJECT, **edit(owner, staff))
    rows = StaffIdentity.objects.filter(pk=identity.pk)
    for user, subject in [(other, SUBJECT), (staff, "another"), (other, "é"), (other, "")]:
        with pytest.raises(IntegrityError), transaction.atomic():
            StaffIdentity.objects.create(user=user, issuer=ISSUER, subject=subject, linked_by=owner)
    with pytest.raises(DatabaseError, match="removed once"), transaction.atomic():
        rows.update(subject="changed", revoked_at=Now(), revoked_by=owner)
    with pytest.raises(IntegrityError), transaction.atomic():
        rows.update(revoked_at=Now())
    links.unlink(**edit(owner, staff))
    with pytest.raises(DatabaseError, match="removed once"), transaction.atomic():
        rows.update(revoked_at=None, revoked_by=None)
    with pytest.raises(DatabaseError, match="removed once"), transaction.atomic():
        rows.delete()
    migration = import_module("accounts.migrations.0021_staff_identity")
    with (
        pytest.raises(DatabaseError, match="Cannot discard"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(migration.REVERSE)
    assert rows.get().revoked_by == owner


@pytest.mark.django_db(transaction=True)
def test_two_owners_linking_same_subject_only_one_succeeds(owner, staff, make_user):
    attempts = [
        edit(owner, staff),
        edit(
            make_user("second-owner", is_superuser=True, is_staff=True), make_user("other", "admin")
        ),
    ]
    start = Barrier(2)

    def submit(change):
        try:
            start.wait(timeout=10)
            return links.link(subject=SUBJECT, **change)
        except ValidationError as error:
            assert "already linked" in str(error)
            return None
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, attempts))
    assert results.count(None) == 1
    assert AuditEvent.objects.get(action=links.LINKED).after == {
        "identity": StaffIdentity.objects.get().pk
    }
