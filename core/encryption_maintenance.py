"""Offline field conversion. Deployment keys and encrypted data are never logged here."""

from django.apps import apps as live_apps
from django.core.exceptions import ImproperlyConfigured
from django.db import connection as default_connection
from django.views.decorators.debug import sensitive_variables

from . import protection

_PURPOSE = "deployment-key-check"
_CHECK = "OpenBGA Lab Ops stored data v1"
_WRONG_KEY = (
    "The deployment encryption keys do not match this database. Check DATA_ENCRYPTION_KEYS. "
    "For activation or rotation, stop all writers and run rotate_data_key before starting them."
)


def _check(value):
    if protection.reveal(value, purpose=_PURPOSE) != _CHECK:
        raise protection.ProtectionError()


def require_current_key():
    """Fail at process start, before a misconfigured worker can accept writes."""
    from .models import DataEncryptionState

    state = DataEncryptionState.objects.filter(pk=1).first()
    if state is None and not protection.enabled():
        return
    if state is not None and protection.current_key(state.check_value):
        try:
            _check(state.check_value)
        except protection.ProtectionError:
            raise ImproperlyConfigured(_WRONG_KEY) from None
        return
    raise ImproperlyConfigured(_WRONG_KEY)


@sensitive_variables()
def convert(apps=live_apps, connection=default_connection):
    """Backfill or rotate one consistent generation, in the caller's transaction."""
    from accounts.protection import reencrypt as factors
    from links.protection import reencrypt as links
    from request_forms.protection import reencrypt as answers

    if not connection.in_atomic_block:
        raise RuntimeError("Field encryption must run inside one transaction.")
    if not protection.enabled():
        raise ImproperlyConfigured("Set DATA_ENCRYPTION_KEYS before converting stored fields.")
    with connection.cursor() as cursor:
        # No old web, job or seed worker may be restarted after this commit. NOWAIT avoids
        # queuing a maintenance operation behind a live application or another rotation.
        cursor.execute(
            "LOCK TABLE core_dataencryptionstate, django_session, mfa_authenticator, "
            "links_externalrecordlink, request_forms_fieldvalue IN ACCESS EXCLUSIVE MODE NOWAIT"
        )
    states = apps.get_model("core", "DataEncryptionState").objects.using(connection.alias)
    state = states.filter(pk=1).first()
    if state is not None:
        _check(state.check_value)
    totals = {
        "authenticator and session rows": factors(apps, connection),
        "person keys": links(apps, connection),
        "form rows": answers(apps, connection),
    }
    if state is None or not protection.current_key(state.check_value):
        states.update_or_create(
            pk=1, defaults={"check_value": protection.protect(_CHECK, purpose=_PURPOSE)}
        )
    return totals
