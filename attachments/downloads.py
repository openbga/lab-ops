"""The answer that sends a stored file to a browser, for every download in the application (a
ticket's files, a document version, a nonconformance's files): as an attachment with a generated
name, the type decided at upload, no sniffing, no caching and a sandboxing content policy, so a
browser never renders it in the application's origin. The caller has authorized the read."""

from django.http import Http404, HttpResponse

from . import scanning


def checked_file_response(item, *, filename):
    """For authorized records storing data on the metadata row, keep the 404 on damage."""
    try:
        scanning.require_available(item, item.data)
    except scanning.IntegrityMismatch as exc:
        raise Http404("No such file.") from exc
    return file_response(
        item.data, content_type=item.content_type, size=item.size, filename=filename
    )


def file_response(data, *, content_type, size, filename):
    response = HttpResponse(bytes(data), content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Content-Length"] = str(size)
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    response["Cache-Control"] = "private, no-store"
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    return response
