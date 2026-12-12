"""The machine API boundary supplies HTTPS enforcement, no-store and cookie removal."""

import hashlib
import io
import re

from django.conf import settings
from django.core.exceptions import SuspiciousOperation
from django.http import HttpResponse
from django.http.multipartparser import MultiPartParser, MultiPartParserError
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from . import intake, policy, provider

_CONTENT_TYPE = re.compile(
    r"multipart/form-data;[ \t]*boundary="
    r'(?P<quote>"?)(?P<boundary>[A-Za-z0-9_.+-]{1,70})(?P=quote)',
    re.ASCII | re.IGNORECASE,
)


@sensitive_variables()
def _multipart(request, raw, boundary):
    # Content-Type isn't signed. Pin its sole boundary to the signed opening and
    # closing delimiters and prevent an unsigned charset from changing the text.
    marker = b"--" + boundary.encode("ascii")
    closing = b"\r\n" + marker + b"--"
    if not raw.startswith(marker + b"\r\n") or not raw.endswith((closing, closing + b"\r\n")):
        raise MultiPartParserError
    meta = {
        "CONTENT_TYPE": f"multipart/form-data; boundary={boundary}",
        "CONTENT_LENGTH": str(len(raw)),
    }
    fields, files = MultiPartParser(meta, io.BytesIO(raw), request.upload_handlers, "utf-8").parse()
    try:
        # Account for every part. Refuse duplicates, dropped parts and ambiguous framing.
        if len(set(fields) | set(files)) + 1 != raw.count(marker):
            return provider.ParsedMail(issue="invalid_headers")
        return provider.parse(fields, files)
    finally:
        for _, uploads in files.lists():
            for upload in uploads:
                upload.close()


@sensitive_variables()
def _receive(request):
    if request.method != "POST":
        return HttpResponse(status=405, headers={"Allow": "POST"})
    if not request.is_secure() or request.META.get("QUERY_STRING"):
        return HttpResponse(status=400)
    if policy.inbound_route() != "webhook" or not policy.active():
        return HttpResponse(status=404)
    content_type = _CONTENT_TYPE.fullmatch(request.META.get("CONTENT_TYPE", ""))
    if not content_type:
        return HttpResponse(status=415)
    raw = request.read(settings.MAX_REQUEST_BODY_BYTES + 1)
    if len(raw) > settings.MAX_REQUEST_BODY_BYTES:
        return HttpResponse(status=413)
    if not provider.authentic(request.headers, raw):
        return HttpResponse(status=401)
    try:
        message = _multipart(request, raw, content_type["boundary"])
    except MultiPartParserError, SuspiciousOperation:
        return HttpResponse(status=400)
    receipt = intake.receive(message, raw_digest=hashlib.sha256(raw).hexdigest())
    return HttpResponse(status=204 if receipt is not None else 404)


@csrf_exempt  # No browser credentials. The provider must sign every POST.
@sensitive_post_parameters()
def receive(request):
    try:
        return _receive(request)
    except Exception:
        # Intake is atomic. Signal a retry without putting mail or database
        # diagnostics into an error report, even if DEBUG is enabled.
        return HttpResponse(status=503)
