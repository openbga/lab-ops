"""Browser step of the authorization code flow. Never redirect to an unverified address."""

import hashlib
import json
import re
import secrets
from urllib.parse import urlencode, urlsplit

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponseNotFound, HttpResponseRedirect
from django.shortcuts import render
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from accounts import confirmation
from core.concurrency import reading_account

from . import authorization, base
from .connection_forms import ConsentForm
from .models import OPTIONAL_CLASSES, Activity

PARAMETERS = {
    "client_id",
    "redirect_uri",
    "response_type",
    "code_challenge",
    "code_challenge_method",
    "state",
    "resource",
    "scope",
}
TITLE = "Connect an assistant"
REVIEW_SECONDS = 600
REVIEW = "assistant_consent"


def _problem(params, requested_actions):
    if params.keys() - PARAMETERS or not params.get("response_type"):
        return "invalid_request"
    if params["response_type"] != "code":
        return "unsupported_response_type"
    if requested_actions is None:
        return "invalid_scope"
    if not params.get("resource"):
        return "invalid_request"
    if params["resource"] != base.resource():
        return "invalid_target"
    if params.get("code_challenge_method") != "S256" or not authorization.valid_challenge(
        params.get("code_challenge", "")
    ):
        return "invalid_request"
    return ""


@sensitive_variables()
def _return(request, client, params, **answer):
    answer["iss"] = base.origin()
    if "state" in params:
        answer["state"] = params["state"]
    # Use the registered address itself. The request can only select an exact match.
    uri = next((url for url in client.redirect_uris if url == params.get("redirect_uri")), None)
    if uri is None:
        return _refuse(request, client)
    separator = "&" if "?" in uri else "?"
    destination = uri + separator + urlencode(answer)
    # Browsers enforce the site's same-origin form policy across redirect chains.
    # End the POST here, then start a fresh navigation to the exact checked callback.
    if "text/html" in request.headers.get("Accept", ""):
        page = render(
            request,
            "assistants/consent_return.html",
            {
                "page_title": "Return to the assistant",
                "destination": destination,
                "host": urlsplit(uri).netloc,
            },
        )
        page["Refresh"] = f"0; url={destination}"
        return page
    return HttpResponseRedirect(destination)


def _refuse(request, client=None, *, params=None, error="invalid_request", recorded=False):
    if request.method == "POST" and params:
        request.session.pop(REVIEW, None)
    denied = error == "access_denied"
    if not recorded:
        with transaction.atomic():
            base.record(
                Activity.Action.REFUSAL,
                account=request.user,
                client_name=client.name if client else "",
                outcome=Activity.Outcome.DENIED if denied else Activity.Outcome.INVALID,
            )
    if params:
        return _return(request, client, params, error=error)
    return render(request, "assistants/consent.html", {"page_title": TITLE}, status=400)


def _snapshot(client, offer, policy):
    """Bind the decision to the exact registration and permissions shown before confirmation."""
    fields = [
        policy.revision,
        client.name,
        client.registration_id,
        list(client.redirect_uris),
        list(offer.tools),
        list(offer.actions),
        list(offer.classes),
        offer.patient,
        list(offer.descriptions),
    ]
    # Keep other registered callback addresses out of the browser's hidden field.
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def authorize(request):
    response = _authorize(request)
    if "Location" in response or "Refresh" in response:
        response["Referrer-Policy"] = "no-referrer"
    else:
        # The confirmation form needs its same-origin POST for Django's CSRF check.
        response["Referrer-Policy"] = "same-origin"
    return response


@sensitive_variables()
def _authorize(request):
    from . import clients, registry

    policy = base.current_policy()
    if not policy.is_enabled or not request.is_secure() or not base.origin():
        return HttpResponseNotFound()
    account = reading_account(request)
    salt = f"assistants.consent:{account.pk}:{request.session.session_key}"
    submitted = request.method == "POST"
    if submitted:
        if request.GET or any(len(items) != 1 for _, items in request.POST.lists()):
            return _refuse(request)
        approval = request.POST.get("approval", "")
        try:
            params, drawn, nonce = signing.loads(approval, salt=salt, max_age=REVIEW_SECONDS)
            if request.session.get(REVIEW) != nonce:
                return _refuse(request)
        except signing.BadSignature:
            return _refuse(request)
    else:
        # A repeated client, destination or state leaves no unambiguous return address.
        if any(len(request.GET.getlist(key)) > 1 for key in ("client_id", "redirect_uri", "state")):
            return _refuse(request)
        if re.search(r"%(?![0-9a-fA-F]{2})", request.META["QUERY_STRING"]):
            return _refuse(request)
        params = request.GET.dict()
        state = params.get("state", "")
        if len(state) > 2048 or any(not " " <= ch <= "~" for ch in state):
            return _refuse(request)
    try:
        client = clients.resolve(params.get("client_id", ""), policy)
    except ValidationError:
        return _refuse(request)
    if not clients.redirect_allowed(client, params.get("redirect_uri", "")):
        return _refuse(request, client)
    if any(len(items) != 1 for _, items in request.GET.lists()):
        return _refuse(request, client, params=params)
    requested_actions = authorization.scope_actions(params.get("scope", authorization.READ_SCOPE))
    if error := _problem(params, requested_actions):
        return _refuse(request, client, params=params, error=error)
    if not base.eligible(request.user, policy):
        return _refuse(request, client, params=params, error="access_denied")
    offer = registry.offer(account, policy, client, requested_actions=requested_actions)
    snapshot = _snapshot(client, offer, policy)
    if submitted:
        if drawn != snapshot or request.POST.get("decision") == "deny":
            return _refuse(request, client, params=params, error="access_denied")
        if request.POST.get("decision") != "approve":
            return _refuse(request, client, params=params)
        form = ConsentForm(request.POST, offer=offer)
        allowed = {
            *form.fields,
            confirmation.PASSWORD_FIELD,
            confirmation.CODE_FIELD,
            "csrfmiddlewaretoken",
            "decision",
        }
        if request.POST.keys() - allowed or any(
            request.POST[name] != "on"
            for name in (*OPTIONAL_CLASSES, "patient", *offer.actions)
            if name in request.POST
        ):
            return _refuse(request, client, params=params)
        if form.is_valid():
            connection, code = authorization.approve(
                user=request.user,
                client=client,
                redirect_uri=params["redirect_uri"],
                challenge=params["code_challenge"],
                tools=offer.tools,
                requested_actions=requested_actions,
                approved_actions=form.approved_actions(),
                classes=form.approved_classes(),
                patient=form.cleaned_data.get("patient", False),
                expected_revision=policy.revision,
            )
            if not connection:
                return _refuse(request, client, params=params, error="access_denied", recorded=True)
            request.session.pop(REVIEW, None)
            return _return(request, client, params, code=code)
    else:
        # Keep only a nonce for the newest approval page in this browser.
        nonce = request.session[REVIEW] = secrets.token_urlsafe()
        approval = signing.dumps([params, snapshot, nonce], salt=salt)
        form = ConsentForm(offer=offer, initial={"approval": approval})
    callback = urlsplit(params["redirect_uri"])
    return render(
        request,
        "assistants/consent.html",
        {
            "page_title": TITLE,
            "assistant": client,
            "destination": callback.netloc,
            "local": callback.scheme == "http",
            "policy": policy,
            "offer": offer,
            "form": form,
            "not_confirming": not form.confirm_fields(),
        },
    )
