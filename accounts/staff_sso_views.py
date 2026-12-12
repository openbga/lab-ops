"""Start a staff sign-in and hand a verified, explicitly linked identity to allauth."""

import hashlib
import json
import secrets
from time import time
from urllib.parse import urlsplit

from allauth.core import ratelimit
from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.http import HttpResponseRedirect
from django.shortcuts import redirect, render
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET, require_POST

PENDING = "staff_provider_login"
LIFETIME = 300


def refuse(request):
    messages.error(
        request,
        "Staff single sign-on did not finish. Try again or sign in with your local account.",
    )
    return redirect("account_login")


def _next(request):
    value = request.POST.get("next", "")
    if value.startswith("/") and url_has_allowed_host_and_scheme(value, allowed_hosts=set()):
        return value
    return settings.LOGIN_REDIRECT_URL


def configuration_id(provider):
    """A changed provider, application or trust policy needs a new sign-in."""
    settings_used = (
        provider.issuer,
        provider.client_id,
        provider.redirect_uri,
        provider.trust_second_factor,
    )
    return _digest(json.dumps(settings_used))


def _digest(state):
    return hashlib.sha256(state.encode()).hexdigest()


def _proof(state):
    # Separate per-attempt values. The browser session retains only the digest of the random
    # state, never the verifier. A change of the server signing key invalidates a pending login.
    return {
        name: salted_hmac(f"accounts.staff-sign-in.{name}", state, algorithm="sha256").hexdigest()
        for name in ("nonce", "verifier")
    }


@never_cache
@require_POST
@csrf_protect
@sensitive_variables()
def begin(request):
    from . import oidc

    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)
    request.session.pop(PENDING, None)
    provider = oidc.provider()
    if provider is None:
        return refuse(request)
    limited = ratelimit.consume_or_429(request, action="login")
    if limited is not None:
        return limited

    state = secrets.token_urlsafe(32)
    try:
        url = oidc.authorize(provider, state=state, **_proof(state))
    except oidc.Unavailable:
        return refuse(request)
    request.session[PENDING] = {
        "digest": _digest(state),
        "started": int(time()),
        "configuration": configuration_id(provider),
        "next": _next(request),
    }
    # Keep form submissions same-origin under the site's content security policy. A browser
    # starts a new navigation from the local handoff page after the POST has finished.
    if "text/html" in request.headers.get("Accept", ""):
        response = render(
            request,
            "account/staff_continue.html",
            {
                "destination": url,
                "host": urlsplit(url).hostname,
                "page_title": "Staff single sign-on",
            },
        )
        response["Refresh"] = f"0; url={url}"
    else:
        response = HttpResponseRedirect(url)
    response["Referrer-Policy"] = "no-referrer"
    return response


def _consume(request, provider):
    pending = request.session.get(PENDING)
    states = request.GET.getlist("state")
    if (
        not pending
        or len(states) != 1
        or not constant_time_compare(pending["digest"], _digest(states[0]))
    ):
        return None
    request.session.pop(PENDING)
    if (
        provider is None
        or not 0 <= time() - pending["started"] < LIFETIME
        or pending["configuration"] != configuration_id(provider)
        or "error" in request.GET
        or ("iss" in request.GET and request.GET.getlist("iss") != [provider.issuer])
        or len(request.GET.getlist("code")) != 1
        or not request.GET.get("code")
    ):
        return None
    # Two responses may arrive before either has saved the browser session.
    if not cache.add(f"staff-sign-in-{pending['digest']}", True, timeout=LIFETIME):
        return None
    return pending["next"]


@never_cache
@require_GET
@sensitive_variables()
def callback(request):
    # A same-origin redirect can otherwise send the callback's query in the referrer.
    response = _finish(request)
    response["Referrer-Policy"] = "no-referrer"
    return response


@sensitive_variables()
def _finish(request):
    from . import oidc

    if request.user.is_authenticated:
        request.session.pop(PENDING, None)
        return redirect(settings.LOGIN_REDIRECT_URL)
    provider = oidc.provider()
    redirect_url = _consume(request, provider)
    if not redirect_url:
        return refuse(request)
    try:
        subject = oidc.identify(provider, code=request.GET["code"], **_proof(request.GET["state"]))
    except oidc.Unavailable:
        return refuse(request)

    from . import staff_identities, staff_login

    identity = staff_identities.find(provider.issuer, subject)
    if identity is None:
        return refuse(request)
    return staff_login.complete(
        request,
        identity,
        redirect_url=redirect_url,
        trust_second_factor=provider.trust_second_factor,
        configuration_id=configuration_id(provider),
    )
