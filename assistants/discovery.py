"""Issuer discovery and the two token grants for registered public clients."""

import re
from urllib.parse import parse_qsl

from django.db import transaction
from django.http import HttpResponse, HttpResponseNotAllowed, JsonResponse, UnreadablePostError
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from . import authorization
from .authorization import ACTION_SCOPES, READ_SCOPE
from .base import origin, record, resource
from .models import Activity


def challenge(invalid):
    metadata = origin() + reverse("assistants:protected")
    value = f'Bearer resource_metadata="{metadata}", scope="{READ_SCOPE}"'
    if invalid:
        value += ', error="invalid_token"'
    return HttpResponse(status=401, headers={"WWW-Authenticate": value})


@csrf_exempt
def protected(request):
    if not request.is_secure():
        return HttpResponse(status=403)
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    return JsonResponse(
        {
            "resource": resource(),
            "authorization_servers": [origin()],
            "bearer_methods_supported": ["header"],
            "scopes_supported": [READ_SCOPE],
        }
    )


@csrf_exempt
def authorization_server(request):
    if not request.is_secure():
        return HttpResponse(status=403)
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    issuer = origin()
    return JsonResponse(
        {
            "issuer": issuer,
            "authorization_endpoint": issuer + reverse("assistants:authorize"),
            "token_endpoint": issuer + reverse("assistants:token"),
            "response_types_supported": ["code"],
            "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none"],
            "scopes_supported": [READ_SCOPE, *ACTION_SCOPES],
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
            "client_id_metadata_document_supported": True,
        }
    )


def permitted_origin(request):
    issuer = origin()
    return request.is_secure() and request.headers.get("Origin", issuer) == issuer


def utf8_request(request, media_type):
    charset = request.content_params.get("charset", "utf-8").lower()
    return request.content_type == media_type and charset in ("utf-8", "utf8")


@sensitive_variables()
def _token_fields(request):
    # QueryDict silently replaces invalid bytes. Exact client, resource and redirect
    # comparisons require an unambiguous UTF-8 form, with each parameter sent once.
    limit = 16 * 1024
    raw = request.read(limit + 1)
    if len(raw) > limit or re.search(rb"%(?![0-9a-fA-F]{2})", raw):
        raise ValueError
    pairs = parse_qsl(
        raw.decode(),
        keep_blank_values=True,
        strict_parsing=True,
        errors="strict",
        max_num_fields=32,
    )
    fields = dict(pairs)
    if len(fields) != len(pairs) or any("\x00" in k + v for k, v in pairs):
        raise ValueError
    return fields


@transaction.atomic
def _refuse(error="invalid_request", *, action=Activity.Action.TOKEN, status=400):
    record(action, outcome=Activity.Outcome.INVALID)
    return JsonResponse({"error": error}, status=status)


@csrf_exempt  # Public OAuth clients present the code and verifier or a refresh token.
@sensitive_post_parameters()
@sensitive_variables()
def token(request):
    if not permitted_origin(request):
        return _refuse(status=403)
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    if not utf8_request(request, "application/x-www-form-urlencoded"):
        return _refuse(status=415)
    if request.META.get("QUERY_STRING") or "Authorization" in request.headers:
        return _refuse()
    try:
        fields = _token_fields(request)
    except ValueError, UnreadablePostError:
        return _refuse()

    grant = fields.get("grant_type")
    action = Activity.Action.REFRESH if grant == "refresh_token" else Activity.Action.TOKEN
    if not grant or not fields.get("client_id") or "client_secret" in fields:
        return _refuse(action=action)
    if fields.get("resource") != resource():
        return _refuse("invalid_target", action=action)
    scope = fields.get("scope")
    if scope is not None and authorization.scope_actions(scope) is None:
        return _refuse("invalid_scope", action=action)

    if grant == "authorization_code":
        if not all(fields.get(k) for k in ("code", "code_verifier", "redirect_uri")):
            return _refuse()
        result = authorization.exchange(
            client_id=fields["client_id"],
            code=fields["code"],
            verifier=fields["code_verifier"],
            redirect_uri=fields["redirect_uri"],
            resource=fields["resource"],
            scope=scope,
        )
    elif grant == "refresh_token":
        if not fields.get("refresh_token"):
            return _refuse(action=action)
        result = authorization.renew(
            client_id=fields["client_id"],
            refresh_token=fields["refresh_token"],
            resource=fields["resource"],
            scope=scope,
        )
    else:
        return _refuse("unsupported_grant_type")
    if result is None:
        return JsonResponse({"error": "invalid_grant"}, status=400)
    if "error" in result:
        return JsonResponse(result, status=400)
    return JsonResponse(result, headers={"Pragma": "no-cache"})
