"""Treat the protocol's addresses as absent until enabled, independently of browser state."""

from django.http import HttpResponseNotFound
from django.utils.cache import add_never_cache_headers

from .base import current_policy, origin

MACHINE_PATHS = frozenset(
    {
        "/mcp",
        "/oauth/token",
        "/.well-known/oauth-protected-resource/mcp",
        "/.well-known/oauth-authorization-server",
    }
)
AUTHORIZE = "/oauth/authorize"


class ProtocolBoundaryMiddleware:
    """Before the session middleware. Only the consent screen accepts browser sign-in."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        machine = request.path_info in MACHINE_PATHS
        if not machine and request.path_info != AUTHORIZE:
            return self.get_response(request)
        if not origin() or not current_policy().is_enabled:
            response = HttpResponseNotFound()
        else:
            if machine:
                request.META.pop("HTTP_COOKIE", None)
                request.COOKIES = {}
            response = self.get_response(request)
        add_never_cache_headers(response)
        return response
