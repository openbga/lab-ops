"""The answer that sends a stored file to a browser, for every download in the application (a
ticket's files, a document version, a nonconformance's files): as an attachment with a generated
name, the type decided at upload, no sniffing, no caching and a sandboxing content policy, so a
browser never renders it in the application's origin. The caller has authorized the read."""

from django.http import HttpResponse


def file_response(data, *, content_type, size, filename):
    response = HttpResponse(bytes(data), content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Content-Length"] = str(size)
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    response["Cache-Control"] = "private, no-store"
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    return response
