"""A signed-in person's grant to one assistant for this deployment."""

import base64
import hashlib
import re
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from accounts.models import User

from . import base, clients
from .models import Activity, Connection, Credential, DeskAction, Disclosure

READ_SCOPE = "mcp:read"
ACTION_SCOPES = {f"mcp:{action}": action for action in DeskAction}
_CODE_LIFE = timedelta(minutes=5)
_ACCESS_LIFE = timedelta(minutes=15)
_WINDOW = timedelta(minutes=1)
_BASE64URL_256 = re.compile(r"[A-Za-z0-9_-]{43}")
_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")


def scope_actions(scope):
    """Return action names in a stable order, or None for an invalid scope."""
    parts = scope.split(" ")
    scopes = set(parts)
    if (
        READ_SCOPE not in scopes
        or len(parts) != len(scopes)
        or scopes - {READ_SCOPE, *ACTION_SCOPES}
    ):
        return None
    return tuple(action for key, action in ACTION_SCOPES.items() if key in scopes)


def valid_challenge(value):
    """An S256 challenge is an unpadded base64url SHA-256 digest."""
    return isinstance(value, str) and _BASE64URL_256.fullmatch(value) is not None


@sensitive_variables()
def _proves_challenge(verifier, challenge):
    if not isinstance(verifier, str) or not _VERIFIER.fullmatch(verifier):
        return False
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return secrets.compare_digest(expected, challenge)


def _selection(values, available, *, required=True):
    return (
        isinstance(values, list | tuple)
        and (values or not required)
        and all(isinstance(value, str) and value in available for value in values)
        and len(set(values)) == len(values)
    )


def _within_offer(offer, tools, classes, patient, approved_actions):
    return (
        _selection(tools, offer.tools)
        and _selection(approved_actions, offer.actions, required=False)
        and _selection(classes, offer.classes)
        and Disclosure.FACTS in classes
        and Disclosure.PATIENT not in classes
        and isinstance(patient, bool)
        and (not patient or offer.patient)
    )


@sensitive_variables()
def _issue(connection, kind, now, expires_at, *, challenge=""):
    raw = secrets.token_urlsafe(32)
    Credential.objects.create(
        connection=connection,
        kind=kind,
        digest=hashlib.sha256(raw.encode("ascii")).hexdigest(),
        created_at=now,
        expires_at=expires_at,
        challenge=challenge,
    )
    return raw


@sensitive_variables()
@transaction.atomic
def approve(
    *,
    user,
    client,
    redirect_uri,
    challenge,
    tools,
    classes,
    patient,
    expected_revision,
    requested_actions=(),
    approved_actions=(),
):
    """Recheck the confirmed choice under the account and policy gates.

    Return (connection, code) or (None, None). Commit a refusal with its audit event too.
    """
    from . import registry

    account = hold_actor(user)
    policy = base.hold_policy()
    resource = base.resource()
    known = isinstance(client, clients.Resolved) and clients.current(client, policy)
    if not (
        known
        and account is not None
        and policy.is_enabled
        and type(expected_revision) is int
        and expected_revision == policy.revision
        and resource
        and clients.redirect_allowed(client, redirect_uri)
        and valid_challenge(challenge)
        and base.eligible(account, policy)
        and (not patient or client.registration_id is not None)
        and _selection(requested_actions, DeskAction.values, required=False)
        and _within_offer(
            registry.offer(account, policy, client, requested_actions=requested_actions),
            tools,
            classes,
            patient,
            approved_actions,
        )
    ):
        base.record(
            Activity.Action.REFUSAL,
            account=account,
            client_name=client.name if known else "",
            outcome=Activity.Outcome.DENIED,
        )
        return None, None

    now = timezone.now()
    connection = Connection.objects.create(
        user=account,
        client_id=client.client_id,
        client_name=client.name,
        registration_id=client.registration_id,
        redirect_uri=redirect_uri,
        resource=resource,
        tools=[*tools, *approved_actions, *registry.supporting_tools(approved_actions)],
        classes=list(classes),
        patient=patient,
        approved_at=now,
        expires_at=now + timedelta(days=policy.lifetime_days),
    )
    code = _issue(connection, Credential.Kind.CODE, now, now + _CODE_LIFE, challenge=challenge)
    base.record(
        Activity.Action.APPROVAL,
        connection=connection,
        classes=[*classes, Disclosure.PATIENT] if patient else classes,
    )
    return connection, code


@sensitive_variables()
def _held(raw, kind):
    """The first read locates the account only. Re-read the grant and credential under
    locks, in the same order for calls, exchanges and renewals, including parallel renewals.
    """
    if not isinstance(raw, str) or not _BASE64URL_256.fullmatch(raw):
        return None, None, base.hold_policy()
    credentials = Credential.objects.filter(
        digest=hashlib.sha256(raw.encode("ascii")).hexdigest(), kind=kind
    )
    owner = credentials.values_list("connection_id", "connection__user_id").first()
    if owner is None:
        return None, None, base.hold_policy()
    connection_id, user_id = owner
    account = hold_actor(User(pk=user_id))
    policy = base.hold_policy()
    connection = (
        Connection.objects.select_for_update().filter(pk=connection_id, user=account).first()
    )
    if connection is None:
        return None, None, policy
    connection.user = account
    credential = credentials.select_for_update().filter(connection=connection).first()
    return connection, credential, policy


def _active_until(connection, credential, policy, now):
    """Apply the same authority and expiry checks to every kind of credential."""
    if credential is None or connection.ended_at is not None:
        return None
    if credential.used_at is not None:
        if credential.kind == Credential.Kind.REFRESH:
            # Return normally so the refusal and the ending both commit.
            base.end(connection, reason="A replaced refresh token was presented again.")
        return None
    until = base.live_until(connection, policy)
    if now >= until:
        base.end(connection, reason="The connection reached its lifetime or inactivity limit.")
        return None
    if (
        credential.expires_at <= now
        or not connection.resource
        or connection.resource != base.resource()
    ):
        return None
    client = clients.Resolved(
        client_id=connection.client_id,
        name=connection.client_name,
        redirect_uris=(connection.redirect_uri,),
        registration_id=connection.registration_id,
    )
    if not policy.is_enabled or not clients.current(client, policy):
        base.end(connection, reason="The laboratory no longer allows this assistant.")
        return None
    if not base.eligible(connection.user, policy):
        return None
    return until


@sensitive_variables()
@transaction.atomic
def _redeem(*, kind, raw, client_id, resource, scope, redirect_uri=None, verifier=None):
    action = Activity.Action.REFRESH if kind == Credential.Kind.REFRESH else Activity.Action.TOKEN
    connection, credential, policy = _held(raw, kind)
    now = timezone.now()
    until = _active_until(connection, credential, policy, now)
    seconds = int(min(_ACCESS_LIFE, until - now).total_seconds()) if until else 0
    if (
        seconds < 1
        or client_id != connection.client_id
        or resource != connection.resource
        or (
            kind == Credential.Kind.CODE
            and (
                redirect_uri != connection.redirect_uri
                or not _proves_challenge(verifier, credential.challenge)
            )
        )
    ):
        base.record(action, connection=connection, outcome=Activity.Outcome.DENIED)
        return None

    # Rotation carries the original approval. An explicit scope must match it exactly.
    granted = {key: name for key, name in ACTION_SCOPES.items() if name in connection.tools}
    if scope is not None and scope_actions(scope) != tuple(granted.values()):
        base.record(action, connection=connection, outcome=Activity.Outcome.DENIED)
        return {"error": "invalid_scope"}

    credential.used_at = now
    credential.save(update_fields=["used_at"])
    access = _issue(connection, Credential.Kind.ACCESS, now, now + timedelta(seconds=seconds))
    refresh = _issue(connection, Credential.Kind.REFRESH, now, connection.expires_at)
    base.record(action, connection=connection)
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": seconds,
        "refresh_token": refresh,
        "scope": " ".join([READ_SCOPE, *granted]),
    }


@sensitive_variables()
def exchange(*, client_id, code, verifier, redirect_uri, resource, scope=None):
    """Exchange a one-use authorization code bound to this client and exact redirect."""
    return _redeem(
        kind=Credential.Kind.CODE,
        raw=code,
        client_id=client_id,
        resource=resource,
        scope=scope,
        verifier=verifier,
        redirect_uri=redirect_uri,
    )


@sensitive_variables()
def renew(*, client_id, refresh_token, resource, scope=None):
    """Rotate a refresh token. Renewal alone does not reset the inactivity clock."""
    return _redeem(
        kind=Credential.Kind.REFRESH,
        raw=refresh_token,
        client_id=client_id,
        resource=resource,
        scope=scope,
    )


@sensitive_variables()
def authorize_call(raw_token):
    """Require status 0 to proceed. A known connection on error is for attribution only.

    The caller holds this transaction through the call and records every outcome.
    """
    from .mutations import authorize_actions

    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Authorize and record an assistant call in one transaction.")
    connection, credential, policy = _held(raw_token, Credential.Kind.ACCESS)
    now = timezone.now()
    if _active_until(connection, credential, policy, now) is None:
        return connection, policy, 401

    if connection.window_start is None or now >= connection.window_start + _WINDOW:
        connection.window_start = now
        connection.calls = 0
    if connection.calls >= policy.calls_per_minute:
        return connection, policy, 429

    connection.calls += 1
    connection.last_used_at = now
    connection.save(update_fields=["window_start", "calls", "last_used_at"])
    authorize_actions(connection, policy)
    return connection, policy, 0
