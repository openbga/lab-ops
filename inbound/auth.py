"""A machine call's authority lasts for its transaction and cannot open a session."""

import re
import secrets
from contextvars import ContextVar
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import connection as database
from django.http import HttpRequest
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.acting import share_access

from .models import Receipt, Token, Window
from .services import digest, eligible, lock_system, machine_account

CALLS_PER_MINUTE = 60
_active = ContextVar("inbound_call", default=None)
_BEARER = re.compile(
    r"(?i:Bearer) ([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})\.([a-zA-Z0-9_-]{43})"
)


@dataclass(frozen=True)
class Call:
    request: HttpRequest
    token: Token
    scope: str
    replay: Receipt | None

    @property
    def actor(self):
        return self.connection.account

    @property
    def system(self):
        return self.connection.system

    @property
    def connection(self):
        return self.token.connection

    def require(self, scope):
        if (
            _active.get() is not self
            or not database.in_atomic_block
            or self.scope != scope
            or (scope and scope not in self.token.scopes)
            or not self.token.is_live
        ):
            raise PermissionDenied


@sensitive_variables()
def authenticate(request):
    """Verify before locking, then re-read the token and policy behind both access gates."""
    match = _BEARER.fullmatch(request.headers.get("Authorization", ""))
    if not match:
        return None
    token_id, secret = match.groups()
    identity = (
        Token.objects.values("connection__account_id", "connection__system_id", "digest")
        .filter(pk=token_id)
        .first()
    )
    if identity is None or not secrets.compare_digest(identity["digest"], digest(secret)):
        return None
    share_access([identity["connection__account_id"]])
    lock_system(identity["connection__system_id"], shared=True)
    token = Token.objects.select_related("connection__account", "connection__system").get(
        pk=token_id
    )
    if (
        token.is_live
        and eligible(token.connection.system)
        and machine_account(token.connection.account)
    ):
        return token
    return None


def within_limit(token):
    """Charge one call to a fixed UTC minute, even when its input is later refused."""
    window = Window.objects.select_for_update().get(token=token)
    minute = timezone.now().replace(second=0, microsecond=0)
    if window.minute != minute:
        window.minute, window.calls = minute, 0
    if window.calls >= CALLS_PER_MINUTE:
        return False
    window.calls += 1
    window.save(update_fields=["minute", "calls"])
    return True
