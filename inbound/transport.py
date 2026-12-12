"""Version 1 JSON transport. A response and its history commit as one unit."""

import hashlib
import json
import math
import re
from dataclasses import dataclass
from functools import wraps
from urllib.parse import parse_qsl

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import connection as database
from django.db import transaction
from django.http import Http404, JsonResponse
from django.utils.cache import add_never_cache_headers
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_variables

from core import modules
from core.audit import record_event

from .auth import Call, _active, authenticate, within_limit
from .models import Activity, Receipt

BODY_LIMIT = 64 * 1024
QUERY_LIMIT = 4096
KEY_GATE = 19576
ERRORS = {
    400: "invalid_request",
    401: "invalid_token",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "too_large",
    415: "unsupported_media_type",
    429: "rate_limited",
}


@dataclass(frozen=True)
class Result:
    body: dict
    status: int = 200
    ticket_ids: tuple | list = ()
    nc_ids: tuple | list = ()


class Problem(Exception):
    def __init__(self, status, code=None):
        self.status = status
        self.code = code or ERRORS.get(status, "server_error")
        super().__init__(self.code)

    def response(self):
        response = JsonResponse({"error": self.code}, status=self.status)
        if self.status == 401:
            response["WWW-Authenticate"] = "Bearer"
        add_never_cache_headers(response)
        return response


def fields(data, *, required=(), optional=()):
    if (
        not isinstance(data, dict)
        or set(required) - data.keys()
        or data.keys() - set(required) - set(optional)
    ):
        raise Problem(400)
    return data


def string(data, key, limit, *, required=True):
    value = data.get(key, "")
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise Problem(400)
    return value.strip()


def _unique(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise Problem(400)
        data[key] = value
    return data


def _validate(value, depth=0):
    # Reject escaped NULs, unpaired surrogates, non-finite numbers and excessive nesting
    # before a submitted string can reach a database comparison or a stored JSON field.
    if depth > 10:
        raise Problem(400)
    if isinstance(value, dict):
        for key, item in value.items():
            _validate(key, depth + 1)
            _validate(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _validate(item, depth + 1)
    elif isinstance(value, str):
        if "\x00" in value:
            raise Problem(400)
        value.encode("utf-8")
    elif isinstance(value, float) and not math.isfinite(value):
        raise Problem(400)


@sensitive_variables()
def _data(request, raw):
    query = request.META.get("QUERY_STRING", "")
    if len(raw) > BODY_LIMIT or len(query) > QUERY_LIMIT:
        raise Problem(413)
    try:
        if request.method == "GET":
            if raw:
                raise Problem(400)
            data = _unique(
                parse_qsl(
                    query,
                    strict_parsing=True,
                    keep_blank_values=True,
                    errors="strict",
                    max_num_fields=50,
                )
            )
        else:
            if query:
                raise Problem(400)
            charset = request.content_params.get("charset", "utf-8").lower()
            if request.content_type != "application/json" or charset != "utf-8":
                raise Problem(415)
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            if not isinstance(data, dict):
                raise Problem(400)
        _validate(data)
    except (ValueError, RecursionError) as exc:
        raise Problem(400) from exc
    return data


def _receipt(connection, key, fingerprint):
    """The advisory lock covers an absent key, too. A hash collision only delays a call."""
    with database.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, hashtext(%s))",
            [KEY_GATE, f"{connection.pk}:{key}"],
        )
    previous = (
        Receipt.objects.select_related("activity").filter(connection=connection, key=key).first()
    )
    if previous and previous.fingerprint != fingerprint:
        raise Problem(409)
    return previous


def _finish(call, operation, key, fingerprint, result):
    if call.replay:
        if result is not None:
            raise RuntimeError("A replay may only recheck authorization.")
        previous = call.replay.activity
        result = Result(call.replay.response, previous.status, previous.ticket_ids, previous.nc_ids)
        outcome = Activity.Outcome.REPLAYED
    else:
        outcome = Activity.Outcome.CHANGED if key else Activity.Outcome.READ
    activity = Activity.objects.create(
        token=call.token,
        scope=call.scope,
        operation=operation,
        outcome=outcome,
        status=result.status,
        ticket_ids=list(result.ticket_ids),
        nc_ids=list(result.nc_ids),
        idempotency_key=key,
    )
    if outcome == Activity.Outcome.CHANGED:
        Receipt.objects.create(
            connection=call.connection,
            key=key,
            fingerprint=fingerprint,
            response=result.body,
            activity=activity,
        )
        record_event(
            actor=call.actor,
            obj=activity,
            action="inbound.changed",
            after={
                "system_id": call.system.pk,
                "token_id": str(call.token.pk),
                "idempotency_key": key,
                "operation": operation,
                "ticket_ids": activity.ticket_ids,
                "nc_ids": activity.nc_ids,
            },
        )
    # PostgreSQL JSON storage can reorder keys. Return a stable representation on retries.
    response = JsonResponse(
        result.body, status=result.status, json_dumps_params={"sort_keys": True}
    )
    add_never_cache_headers(response)
    return response


@sensitive_variables()
def _serve(request, raw, token, operation, scope, method, mutation, handler, kwargs):
    if request.method != method:
        raise Problem(405)
    if scope and scope not in token.scopes:
        raise Problem(403)
    key, fingerprint, replay = "", "", None
    if mutation:
        key = request.headers.get("Idempotency-Key", "")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key):
            raise Problem(400)
    data = _data(request, raw)
    if mutation:
        prefix = f"{method}\0{operation}\0{request.path_info}\0".encode()
        fingerprint = hashlib.sha256(prefix + raw).hexdigest()
        replay = _receipt(token.connection, key, fingerprint)
    call = Call(request, token, scope, replay)
    # Only this dispatch can activate a call, and only as long as this handler runs.
    with _active.set(call):
        call.require(scope)
        result = handler(call, data, **kwargs)
    if not token.is_live:
        raise Problem(401)
    return _finish(call, operation, key, fingerprint, result)


def endpoint(operation, scope="", *, method="GET", mutation=False):
    """Run the handler even on a replay, so its current grant checks always precede disclosure."""
    if mutation and method == "GET":
        raise ValueError("A change requires a request body.")

    def decorator(handler):
        @csrf_exempt
        @wraps(handler)
        @sensitive_variables()
        def view(request, **kwargs):
            if not request.is_secure():
                return Problem(400, "https_required").response()
            raw = request.read(BODY_LIMIT + 1)
            with transaction.atomic():
                if scope.startswith("nc."):
                    try:
                        modules.lock_enabled("nonconformance")
                    except modules.ModuleOff:
                        return Problem(404).response()
                token = authenticate(request)
                if token is None:
                    return Problem(401).response()
                if not within_limit(token):
                    return Problem(429).response()
                # Roll back every domain write on refusal, retaining only the counter
                # and a content-free record of the authenticated attempt.
                try:
                    with transaction.atomic():
                        return _serve(
                            request, raw, token, operation, scope, method, mutation, handler, kwargs
                        )
                except Problem as exc:
                    problem = exc
                except Http404, ObjectDoesNotExist:
                    problem = Problem(404)
                except PermissionDenied:
                    problem = Problem(403)
                except ValidationError:
                    problem = Problem(400)
                Activity.objects.create(
                    token=token,
                    scope=scope,
                    operation=operation,
                    outcome=Activity.Outcome.REFUSED,
                    status=problem.status,
                )
                response = problem.response()
                if problem.status == 405:
                    response["Allow"] = method
                return response

        return view

    return decorator


@endpoint("capabilities")
def capabilities(call, data):
    fields(data)
    states = {}
    if any(scope.startswith("nc.") for scope in call.token.scopes):
        states["nonconformance"] = modules.is_enabled("nonconformance")
    return Result(
        {
            "scopes": call.token.scopes,
            "expires_at": call.token.expires_at.isoformat(),
            "modules": states,
        }
    )


@csrf_exempt
def missing(request):
    return Problem(404).response()
