"""Encrypted factor enrollment, authentication, and maintenance with synthetic data."""

import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.totp.internal import auth as totp
from django.apps import apps
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.db import connection
from django.urls import reverse

from accounts.protection import AUTHENTICATOR_PURPOSE, PENDING_TOTP_PURPOSE, reencrypt
from core import protection

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db

OLD_KEY = b"first synthetic encryption key!!"
NEW_KEY = b"next synthetic encryption key!!!"


def test_pending_setup_and_factor_usage_keep_secrets_encrypted(
    client, make_user, monkeypatch, settings
):
    settings.DATA_ENCRYPTION_KEYS = {"initial": OLD_KEY}
    person = make_user("factor-protected")
    client.force_login(person)
    assert client.post(reverse("account_reauthenticate"), {"password": PASSWORD}).status_code == 302

    url = reverse("mfa_activate_totp")
    page = client.get(url)
    assert page.status_code == 200
    secret = page.context["form"].secret
    pending = Session.objects.get(pk=client.session.session_key).get_decoded()[
        totp.SECRET_SESSION_KEY
    ]
    assert protection.is_protected(pending)
    assert protection.reveal(pending, purpose=PENDING_TOTP_PURPOSE) == secret

    settings.DATA_ENCRYPTION_KEYS = {"rotated": NEW_KEY, "initial": OLD_KEY}
    assert reencrypt(apps, connection) == 1
    settings.DATA_ENCRYPTION_KEYS = {"rotated": NEW_KEY}
    rotated_pending = client.session[totp.SECRET_SESSION_KEY]
    assert rotated_pending != pending
    assert protection.reveal(rotated_pending, purpose=PENDING_TOTP_PURPOSE) == secret

    counter = 20_000
    monkeypatch.setattr(totp, "yield_hotp_counters_from_time", lambda: iter([counter]))
    value = totp.hotp_value(secret, counter)
    wrong = totp.format_hotp_value((value + 1) % 10**totp.app_settings.TOTP_DIGITS)
    assert client.post(url, {"code": wrong}).status_code == 200
    assert client.session[totp.SECRET_SESSION_KEY] == rotated_pending
    assert not Authenticator.objects.filter(user=person).exists()

    code = totp.format_hotp_value(value)
    assert client.post(url, {"code": code}).url == reverse("mfa_view_recovery_codes")
    assert totp.SECRET_SESSION_KEY not in client.session
    app = Authenticator.objects.get(user=person, type=Authenticator.Type.TOTP)
    recovery = Authenticator.objects.get(user=person, type=Authenticator.Type.RECOVERY_CODES)
    assert protection.is_protected(app.data["secret"])
    assert protection.is_protected(recovery.data["seed"])
    assert protection.reveal(app.data["secret"], purpose=AUTHENTICATOR_PURPOSE) == secret
    assert app.wrap().validate_code(code)

    codes = recovery.wrap().get_unused_codes()
    assert codes
    assert recovery.wrap().validate_code(codes[0])
    recovery.refresh_from_db()
    assert recovery.data["used_mask"] == 1
    assert protection.is_protected(recovery.data["seed"])
    assert recovery.wrap().get_unused_codes() == codes[1:]


def test_backfill_and_rotation_preserve_used_status_sessions_and_other_data(make_user, settings):
    settings.DATA_ENCRYPTION_KEYS = {}
    person = make_user("factor-legacy")
    legacy_person = make_user("factor-migrated")
    secret = totp.generate_totp_secret()
    app = totp.TOTP.activate(person, secret).instance
    recovery = RecoveryCodes.activate(person)
    seed = recovery.instance.data["seed"]
    recovery.mark_as_viewed()
    codes = recovery.get_unused_codes()
    assert recovery.validate_code(codes[0])
    recovery_data = recovery.instance.data.copy()
    migrated_codes = ["legacy-unused-one", "legacy-unused-two"]
    migrated = Authenticator.objects.create(
        user=legacy_person,
        type=Authenticator.Type.RECOVERY_CODES,
        data={"migrated_codes": migrated_codes},
    )
    other_factor = Authenticator.objects.create(
        user=person, type=Authenticator.Type.WEBAUTHN, data={"credential": "synthetic"}
    )
    pending_secret = totp.generate_totp_secret()
    pending = SessionStore()
    pending.update({totp.SECRET_SESSION_KEY: pending_secret, "test_marker": 3})
    pending.create()
    pending_record = Session.objects.get(pk=pending.session_key)
    unrelated = SessionStore()
    unrelated["test_marker"] = 7
    unrelated.create()
    unrelated_record = Session.objects.get(pk=unrelated.session_key)

    assert reencrypt(apps, connection) == 0
    settings.DATA_ENCRYPTION_KEYS = {"initial": OLD_KEY}
    assert reencrypt(apps, connection) == 4
    app.refresh_from_db()
    first_secret = app.data["secret"]
    assert protection.is_protected(first_secret)
    assert reencrypt(apps, connection) == 0

    settings.DATA_ENCRYPTION_KEYS = {"rotated": NEW_KEY, "initial": OLD_KEY}
    assert reencrypt(apps, connection) == 4
    assert reencrypt(apps, connection) == 0
    settings.DATA_ENCRYPTION_KEYS = {"rotated": NEW_KEY}

    app.refresh_from_db()
    assert app.data["secret"] != first_secret
    assert protection.reveal(app.data["secret"], purpose=AUTHENTICATOR_PURPOSE) == secret

    recovery.instance.refresh_from_db()
    updated_data = recovery.instance.data
    assert updated_data["used_mask"] == recovery_data["used_mask"] == 1
    assert updated_data["viewed_at"] == recovery_data["viewed_at"]
    assert protection.reveal(updated_data["seed"], purpose=AUTHENTICATOR_PURPOSE) == seed
    assert recovery.get_unused_codes() == codes[1:]

    migrated.refresh_from_db()
    unused = migrated.wrap()
    assert all(protection.is_protected(code) for code in migrated.data["migrated_codes"])
    assert unused.get_unused_codes() == migrated_codes
    assert unused.validate_code(migrated_codes[0])
    assert not unused.validate_code(migrated_codes[0])
    assert unused.get_unused_codes() == migrated_codes[1:]
    other_factor.refresh_from_db()
    assert other_factor.data == {"credential": "synthetic"}

    updated_pending = Session.objects.get(pk=pending.session_key)
    updated_session = updated_pending.get_decoded()
    assert (
        protection.reveal(updated_session[totp.SECRET_SESSION_KEY], purpose=PENDING_TOTP_PURPOSE)
        == pending_secret
    )
    assert updated_session["test_marker"] == 3
    assert updated_pending.expire_date == pending_record.expire_date
    updated_unrelated = Session.objects.get(pk=unrelated.session_key)
    assert updated_unrelated.session_data == unrelated_record.session_data
