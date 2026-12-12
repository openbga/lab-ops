"""One stateless, authenticated JSON-RPC request per HTTPS POST."""

import base64
import json
import math
import re

from django.db import transaction
from django.http import HttpResponse, HttpResponseNotAllowed, JsonResponse, UnreadablePostError
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_variables

from . import authorization, base, discovery
from .models import Activity

CURRENT = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26")
VERSIONS = (CURRENT, *LEGACY)
PROTOCOL = "io.modelcontextprotocol/protocolVersion"
CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
SERVER_INFO = {"name": "OpenBGA Lab Ops", "version": "0.1.0"}
METHODS = {
    "server/discover",
    "tools/list",
    "tools/call",
    "initialize",
    "notifications/initialized",
    "ping",
}
ERRORS = {
    -32700: "Parse error",
    -32600: "Invalid request",
    -32601: "Method not found",
    -32602: "Invalid params",
    -32020: "Header mismatch",
    -32022: "Unsupported protocol version",
}


class ProtocolError(Exception):
    def __init__(self, code, *, data=None, status=400):
        self.status = status
        self.error = {"code": code, "message": ERRORS[code]}
        if data is not None:
            self.error["data"] = data


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _validate_values(value):
    # PostgreSQL text fields cannot accept NUL or unpaired surrogates.
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError
        value.encode()
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError
    elif isinstance(value, dict):
        for key, item in value.items():
            _validate_values(key)
            _validate_values(item)
    elif isinstance(value, list):
        for item in value:
            _validate_values(item)


@sensitive_variables()
def _message(request):
    if not discovery.utf8_request(request, "application/json"):
        raise ProtocolError(-32600, status=415)
    accepted = {(t.main_type, t.sub_type) for t in request.accepted_types}
    if not {("application", "json"), ("text", "event-stream")} <= accepted:
        raise ProtocolError(-32600, status=406)
    try:
        limit = 64 * 1024
        body = request.read(limit + 1)
        if len(body) > limit:
            raise ProtocolError(-32600, status=413)
        message = json.loads(body.decode(), object_pairs_hook=_unique_object)
        _validate_values(message)
    except ValueError, RecursionError, UnreadablePostError:
        raise ProtocolError(-32700) from None
    if not isinstance(message, dict) or message.keys() - {"jsonrpc", "method", "id", "params"}:
        raise ProtocolError(-32600)
    return message


def _check_headers(headers, method, params, *, modern):
    if modern or "Mcp-Method" in headers:
        if headers.get("Mcp-Method") != method or not re.fullmatch(r"[!-~]+", method):
            raise ProtocolError(-32020)
    if method == "tools/call" and not isinstance(params.get("name"), str):
        raise ProtocolError(-32602)
    if "Mcp-Name" not in headers and not (modern and method == "tools/call"):
        return
    name = headers.get("Mcp-Name", "")
    if not re.fullmatch(r"[\t -~]+", name) or name != name.strip():
        raise ProtocolError(-32020)
    if name.startswith("=?base64?") and name.endswith("?="):
        try:
            encoded = name.removeprefix("=?base64?").removesuffix("?=")
            name = base64.b64decode(encoded, validate=True).decode()
        except ValueError:
            raise ProtocolError(-32020) from None
    key = "uri" if method == "resources/read" else "name"
    if name != params.get(key):
        raise ProtocolError(-32020)


def _modern(headers, method, params):
    """A versionless legacy POST uses the first Streamable HTTP revision."""
    version = headers.get("MCP-Protocol-Version")
    meta = params.get("_meta", {})
    if not isinstance(meta, dict):
        raise ProtocolError(-32602)
    if method == "initialize":
        # An initialization proposes a legacy version, before any negotiation.
        if version is not None and version != params.get("protocolVersion"):
            raise ProtocolError(-32020)
        return False
    if not {PROTOCOL, CAPABILITIES, CLIENT_INFO}.intersection(meta):
        if version is not None and version not in VERSIONS:
            raise ProtocolError(-32022, data={"requested": version, "supported": VERSIONS})
        mirrored = "Mcp-Method" in headers or "Mcp-Name" in headers
        if method != "server/discover" and (
            version in LEGACY or (version is None and not mirrored)
        ):
            return False
    requested = meta.get(PROTOCOL)
    if not isinstance(requested, str) or not isinstance(meta.get(CAPABILITIES), dict):
        raise ProtocolError(-32602)
    if CLIENT_INFO in meta and not _client_info(meta[CLIENT_INFO]):
        raise ProtocolError(-32602)
    if requested != version:
        raise ProtocolError(-32020)
    if requested != CURRENT:
        raise ProtocolError(-32022, data={"requested": requested, "supported": VERSIONS})
    return True


def _client_info(value):
    return isinstance(value, dict) and all(
        isinstance(value.get(key), str) for key in ("name", "version")
    )


def _initialize(params):
    version = params.get("protocolVersion")
    if (
        not isinstance(version, str)
        or not isinstance(params.get("capabilities"), dict)
        or not _client_info(params.get("clientInfo"))
    ):
        raise ProtocolError(-32602)
    return {
        "protocolVersion": version if version in LEGACY else LEGACY[0],
        "capabilities": {"tools": {}},
        "serverInfo": SERVER_INFO,
    }


@sensitive_variables()
def _dispatch(request, message, connection, policy):
    from . import registry

    method = message["method"]
    params = message.get("params", {})
    if not isinstance(params, dict):
        raise ProtocolError(-32602)
    modern = _modern(request.headers, method, params)
    _check_headers(request.headers, method, params, modern=modern)
    if "id" not in message:
        if not modern and method == "notifications/initialized":
            return HttpResponse(status=202), {}
        raise ProtocolError(-32600)

    audit = {}
    if method == "initialize":
        result = _initialize(params)
    elif method == "ping" and not modern:
        result = {}
    elif method == "server/discover":
        result = {"supportedVersions": VERSIONS, "capabilities": {"tools": {}}}
    elif method == "tools/list":
        if "cursor" in params:  # The entire authorized catalog fits in one reply.
            raise ProtocolError(-32602)
        result = {"tools": registry.list_tools(connection, policy)}
    elif method == "tools/call":
        try:
            call = registry.invoke(connection, policy, params["name"], params.get("arguments", {}))
        except registry.UnknownTool:
            raise ProtocolError(-32602) from None
        result = call.result
        # Only a name accepted by the registry can be used as an operation.
        audit = {
            "operation": params["name"],
            "outcome": call.outcome,
            "object_type": call.object_type,
            "object_id": call.object_id,
            "row_count": call.row_count,
            "classes": call.classes,
        }
    else:
        raise ProtocolError(-32601, status=404)

    if modern:
        result = {
            **result,
            "resultType": "complete",
            "_meta": {"io.modelcontextprotocol/serverInfo": SERVER_INFO},
        }
        if method in ("server/discover", "tools/list"):
            result.update(ttlMs=0, cacheScope="private")
    return JsonResponse({"jsonrpc": "2.0", "id": message["id"], "result": result}), audit


@csrf_exempt  # No browser credentials. Every POST needs an access token.
@sensitive_variables()
def mcp(request):
    if not discovery.permitted_origin(request):
        with transaction.atomic():
            base.record(Activity.Action.CALL, outcome=Activity.Outcome.DENIED)
        return HttpResponse(status=403)
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    # Read the bounded POST before taking the account, policy and grant locks.
    # Authenticate even malformed requests before sending any protocol details.
    try:
        message = _message(request)
    except ProtocolError as error:
        return _answer(request, {}, error)
    return _answer(request, message)


@transaction.atomic
@sensitive_variables()
def _answer(request, message, malformed=None):
    method = message.get("method")
    operation = method if isinstance(method, str) and method in METHODS else ""
    bearer = re.fullmatch(
        r"Bearer +([a-zA-Z0-9._~+/-]+=*)", request.headers.get("Authorization", ""), re.I | re.A
    )
    connection, policy, status = authorization.authorize_call(bearer[1] if bearer else "")
    if not policy.is_enabled:
        return HttpResponse(status=404)
    if status:
        limited = status == 429
        base.record(
            Activity.Action.CALL,
            connection=connection,
            operation=operation,
            outcome=Activity.Outcome.LIMITED if limited else Activity.Outcome.DENIED,
        )
        if limited:
            return HttpResponse(status=429, headers={"Retry-After": "60"})
        return discovery.challenge(invalid=bool(bearer))

    envelope = {"jsonrpc": "2.0"}
    try:
        if malformed:
            raise malformed
        if "id" in message:
            if type(message["id"]) not in (str, int):
                raise ProtocolError(-32600)
            envelope["id"] = message["id"]
        if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
            raise ProtocolError(-32600)
        response, audit = _dispatch(request, message, connection, policy)
    except ProtocolError as error:
        response = JsonResponse({**envelope, "error": error.error}, status=error.status)
        audit = {"outcome": Activity.Outcome.INVALID}

    audit.setdefault("operation", operation)
    base.record(Activity.Action.CALL, connection=connection, **audit)
    return response
