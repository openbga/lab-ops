"""Isolate the machine namespace before browser session and HTTPS redirect middleware."""

from django.utils.cache import add_never_cache_headers

from core.modules import is_enabled

from .transport import Problem


class ApiBoundaryMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path_info.startswith("/api/v1/"):
            return self.get_response(request)
        request.META.pop("HTTP_COOKIE", None)
        request.COOKIES = {}
        if request.path_info.startswith("/api/v1/nonconformances/") and not is_enabled(
            "nonconformance"
        ):
            return Problem(404).response()
        if not request.is_secure():
            return Problem(400, "https_required").response()
        response = self.get_response(request)
        # The global length check or exception handler can refuse before a view answers.
        if response.status_code >= 400 and response.get("Content-Type") != "application/json":
            return Problem(response.status_code).response()
        add_never_cache_headers(response)
        return response
