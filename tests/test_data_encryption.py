"""A deployment key never belongs in database rows, stdout or configuration errors."""

import base64
from io import StringIO

import pytest
from allauth.mfa.models import Authenticator
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction

from accounts.protection import AUTHENTICATOR_PURPOSE
from core import demo, protection
from core.encryption_maintenance import convert, require_current_key
from core.models import DataEncryptionState
from links.models import ExternalRecordLink, ExternalSystem
from links.protection import person_lookup

OLD = {"first": b"1" * 32}
NEW = {"second": b"2" * 32}
VALUE = "synthetic value — ü / 123"


def encoded(key):
    return base64.urlsafe_b64encode(key).decode()


def test_parse_order_and_validation_hide_malformed_keys():
    assert protection.parse_keys("") == {}
    first = encoded(OLD["first"])
    second = encoded(NEW["second"])
    keys = protection.parse_keys(f"second:{second}, first:{first}")
    assert list(keys.items()) == list((NEW | OLD).items())
    for bad in (
        f"invalid:{first}!",
        "no-key",
        f"one:{first},one:{second}",
        f"one:{first},two:{first}",
        f":{first}",
        f"longer than permitted:{first}",
        "too-short:" + encoded(b"1" * 31),
        "trailing:" + first + ",",
    ):
        with pytest.raises(ImproperlyConfigured) as raised:
            protection.parse_keys(bad)
        assert bad not in str(raised.value)
        assert first not in str(raised.value)


def test_envelopes_and_search_digests_are_independent(settings):
    settings.DATA_ENCRYPTION_KEYS = OLD
    purpose = "test-answer"
    sealed = protection.protect(VALUE, purpose=purpose)
    assert VALUE not in sealed and protection.current_key(sealed)
    assert sealed != protection.protect(VALUE, purpose=purpose)
    assert protection.reveal(sealed, purpose=purpose) == VALUE
    digest = protection.digest(VALUE, purpose=purpose)
    assert len(digest) == 64 and digest == protection.digest(VALUE, purpose=purpose)
    assert digest != protection.digest(VALUE, purpose="other")
    assert digest != protection.digest(VALUE.upper(), purpose=purpose)
    for bad in (VALUE, sealed[:-4], sealed + "+", sealed.replace(":first:", ":other:")):
        with pytest.raises(protection.ProtectionError) as raised:
            protection.reveal(bad, purpose=purpose)
        assert bad not in str(raised.value)
    with pytest.raises(protection.ProtectionError):
        protection.reveal(sealed, purpose="other")
    settings.DATA_ENCRYPTION_KEYS = {}
    with pytest.raises(protection.ProtectionError):
        protection.reveal(sealed, purpose=purpose)
    with pytest.raises(protection.ProtectionError):
        protection.digest(VALUE, purpose=purpose)


def rotate():
    output = StringIO()
    call_command("rotate_data_key", stdout=output)
    return output.getvalue()


@pytest.mark.django_db(transaction=True)
def test_activate_rotate_restart_and_keep_recent_key_only(staff, settings):
    settings.DATA_ENCRYPTION_KEYS = {}
    require_current_key()
    with pytest.raises(CommandError, match="Set DATA_ENCRYPTION_KEYS"):
        rotate()
    person = staff("synthetic-operator", "admin")
    system = ExternalSystem.objects.create(name="Example source", key="sample-source")
    link = ExternalRecordLink.objects.create(
        record_type="patient",
        identifier=VALUE,
        display_label="Synthetic link",
        is_person=True,
        system=system,
        created_by=person,
    )
    factor = Authenticator.objects.create(
        user=person, type=Authenticator.Type.TOTP, data={"secret": "SYNTHETIC"}
    )
    settings.DATA_ENCRYPTION_KEYS = OLD
    with pytest.raises(ImproperlyConfigured, match="rotate_data_key"):
        require_current_key()
    out = rotate()
    assert "person keys: 1" in out and VALUE not in out and "SYNTHETIC" not in out
    require_current_key()
    assert "core_dataencryptionstate" not in demo.business_tables()
    factor.refresh_from_db()
    first = factor.data["secret"]
    assert protection.current_key(first)
    link.refresh_from_db()
    assert link.identifier != VALUE and link.person_key() == VALUE
    assert ExternalRecordLink.objects.get(**person_lookup(VALUE)) == link
    for keys in ({}, NEW, {"first": NEW["second"]}, NEW | OLD):
        settings.DATA_ENCRYPTION_KEYS = keys
        with pytest.raises(ImproperlyConfigured, match="do not match"):
            require_current_key()
    settings.DATA_ENCRYPTION_KEYS = NEW
    with pytest.raises(CommandError, match="No changes were committed"):
        rotate()
    settings.DATA_ENCRYPTION_KEYS = NEW | OLD
    assert "person keys: 1" in rotate()
    settings.DATA_ENCRYPTION_KEYS = NEW
    require_current_key()
    factor.refresh_from_db()
    assert first != factor.data["secret"]
    assert protection.reveal(factor.data["secret"], purpose=AUTHENTICATOR_PURPOSE) == "SYNTHETIC"
    assert ExternalRecordLink.objects.get(**person_lookup(VALUE)).person_key() == VALUE
    timestamp = DataEncryptionState.objects.get().activated_at
    assert rotate().count(": 0") == 3
    assert timestamp == DataEncryptionState.objects.get().activated_at


@pytest.mark.django_db(transaction=True)
def test_failed_last_stage_rolls_back_earlier_tables_and_state(staff, settings, monkeypatch):
    from request_forms import protection as answers

    settings.DATA_ENCRYPTION_KEYS = OLD
    person = staff("rollback-example", "admin")
    factor = Authenticator.objects.create(
        user=person, type=Authenticator.Type.TOTP, data={"secret": "EXAMPLE"}
    )

    def fail(*args):
        factor.refresh_from_db()
        assert protection.current_key(factor.data["secret"])
        raise protection.ProtectionError()

    monkeypatch.setattr(answers, "reencrypt", fail)
    with pytest.raises(CommandError, match="No changes were committed"):
        rotate()
    factor.refresh_from_db()
    assert factor.data == {"secret": "EXAMPLE"}
    assert not DataEncryptionState.objects.exists()
    with pytest.raises(RuntimeError, match="transaction"):
        convert()


@pytest.mark.django_db(transaction=True)
def test_command_refuses_to_wait_behind_an_active_writer(settings):
    from concurrent.futures import ThreadPoolExecutor

    settings.DATA_ENCRYPTION_KEYS = OLD

    def blocked():
        try:
            with pytest.raises(CommandError, match="stop all writers"):
                rotate()
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("LOCK TABLE request_forms_fieldvalue IN ROW EXCLUSIVE MODE")
            pool.submit(blocked).result(timeout=15)
    assert not DataEncryptionState.objects.exists()
