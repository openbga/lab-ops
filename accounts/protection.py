"""Deployment-key protection for sign-in secrets."""

from allauth.mfa.adapter import DefaultMFAAdapter
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal.auth import SECRET_SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
from django.views.decorators.debug import sensitive_variables

from core import protection

AUTHENTICATOR_PURPOSE = "authenticator"
PENDING_TOTP_PURPOSE = "pending-totp"


class EncryptedMFAAdapter(DefaultMFAAdapter):
    @sensitive_variables()
    def encrypt(self, text: str) -> str:
        return protection.protect(text, purpose=AUTHENTICATOR_PURPOSE)

    @sensitive_variables()
    def decrypt(self, encrypted_text: str) -> str:
        return protection.reveal(encrypted_text, purpose=AUTHENTICATOR_PURPOSE)


@sensitive_variables()
def _rewrap(value: str, *, purpose: str) -> str:
    if not isinstance(value, str):
        raise protection.ProtectionError()
    if protection.is_protected(value):
        plaintext = protection.reveal(value, purpose=purpose)
        if protection.current_key(value):
            return value
    else:
        plaintext = value
    return protection.protect(plaintext, purpose=purpose)


@sensitive_variables()
def _reencrypt_authenticators(apps, connection) -> int:
    factors = apps.get_model("mfa", "Authenticator").objects.using(connection.alias)
    supported = factors.filter(
        type__in=[Authenticator.Type.TOTP, Authenticator.Type.RECOVERY_CODES]
    )
    changed = 0
    for pk, factor_type, data in supported.values_list("pk", "type", "data").iterator():
        if not isinstance(data, dict):
            raise protection.ProtectionError()
        rewritten = data.copy()
        field = "secret" if factor_type == Authenticator.Type.TOTP else "seed"
        if field in data:
            rewritten[field] = _rewrap(data[field], purpose=AUTHENTICATOR_PURPOSE)
        migrated = data.get("migrated_codes")
        if factor_type == Authenticator.Type.RECOVERY_CODES and migrated is not None:
            if not isinstance(migrated, list):
                raise protection.ProtectionError()
            rewritten["migrated_codes"] = [
                _rewrap(code, purpose=AUTHENTICATOR_PURPOSE) for code in migrated
            ]
        if rewritten != data:
            changed += factors.filter(pk=pk).update(data=rewritten)
    return changed


@sensitive_variables()
def _reencrypt_pending_totp(apps, connection) -> int:
    sessions = apps.get_model("sessions", "Session").objects.using(connection.alias)
    store = SessionStore()
    changed = 0
    for pk, encoded in sessions.values_list("pk", "session_data").iterator():
        data = store.decode(encoded)
        if SECRET_SESSION_KEY in data:
            secret = data[SECRET_SESSION_KEY]
            rewritten = _rewrap(secret, purpose=PENDING_TOTP_PURPOSE)
            if rewritten != secret:
                data[SECRET_SESSION_KEY] = rewritten
                changed += sessions.filter(pk=pk).update(session_data=store.encode(data))
    return changed


@sensitive_variables()
def reencrypt(apps, connection) -> int:
    """Backfill and rotate stored MFA values under the caller's table locks."""
    if not protection.enabled():
        return 0
    return _reencrypt_authenticators(apps, connection) + _reencrypt_pending_totp(apps, connection)
