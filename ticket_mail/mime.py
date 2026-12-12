"""Parse bounded mailbox messages. A POP3 delivery has no authenticated sender evidence."""

import codecs
import re
from dataclasses import replace
from email import policy
from email.errors import MessageError
from email.message import EmailMessage
from email.parser import BytesParser

from django.conf import settings
from django.core.exceptions import ValidationError

from attachments import inspection, limits

from . import provider

_SEPARATOR = re.compile(rb"\r?\n\r?\n")
# Bound the parser's per-line allocations even for a stream of empty lines.
# A 50 MiB wire message with base64 wrapped at 76 columns needs under 700k lines.
_MAX_LINES = 1_000_000
_MIME_HEADERS = ("content-type", "content-disposition", "content-transfer-encoding", "mime-version")
_CHARSETS = re.compile(
    r"ascii|utf-8(-sig)?|iso8859-\d+|cp125[0-8]|shift_jis|iso2022_jp|euc_jp|euc_kr|gbk|gb18030|big5"
)


def max_message_bytes():
    return min(settings.MAX_REQUEST_BODY_BYTES, limits.CEILING_BYTES)


class _BadAttachment(ValueError):
    pass


class _Part(EmailMessage):
    """Bound the tree as the parser builds it, before it recurses into another part."""

    depth = 0
    header_bytes = 0

    def attach(self, payload):
        kind = self.get_content_type()
        count = len(self.get_payload() or ())
        if kind == "multipart/mixed" and self.depth == 0:
            if count > min(limits.max_files(), 100):
                raise _BadAttachment
        elif kind != "multipart/alternative" or self.depth > 1 or count >= 2:
            raise ValueError
        payload.depth = self.depth + 1
        super().attach(payload)

    def set_raw(self, name, value):
        self.header_bytes += len(name) + len(value) + 2
        if self.header_bytes > provider.TEXT_LIMIT:
            raise ValueError
        if name.lower() in _MIME_HEADERS and name in self:
            raise ValueError
        super().set_raw(name, value)


def _routing(raw):
    separator = _SEPARATOR.search(raw, 0, provider.TEXT_LIMIT + 4)
    if not separator:
        raise ValueError
    headers, message = provider.routing_headers(raw[: separator.start()].decode("utf-8"))
    if len(headers.get_all("Return-Path", [])) > 1 or any(
        name in headers and not provider.address(headers[name]) for name in ("Sender", "Reply-To")
    ):
        raise ValueError
    return message


def _decoded(part):
    encoding = part.get("Content-Transfer-Encoding", "").strip().lower()
    if encoding not in ("", "7bit", "8bit", "base64", "quoted-printable") or part.is_multipart():
        raise ValueError
    if encoding == "quoted-printable":
        encoded = part.get_payload()
        if not encoded.isascii() or re.search(r"=(?![0-9A-Fa-f]{2}|\r?\n)", encoded):
            raise ValueError
    data = part.get_payload(decode=True)
    if encoding == "7bit" and not data.isascii():
        raise ValueError
    return data


def _body(part):
    if part.get_content_type() == "multipart/alternative":
        alternatives = list(part.iter_parts())
    else:
        alternatives = [part]
    text = None
    for item in alternatives:
        if item.is_attachment() or item.get_filename() is not None:
            raise ValueError
        kind = item.get_content_type()
        if kind not in ("text/plain", "text/html") or (kind == "text/plain" and text is not None):
            raise ValueError
        data = _decoded(item)
        if kind == "text/plain":
            if len(data) > provider.TEXT_LIMIT:
                raise ValueError
            charset = codecs.lookup(item.get_content_charset("utf-8")).name
            if not _CHARSETS.fullmatch(charset):
                raise ValueError
            text = data.decode(charset)
    return text or ""


def _files(parts):
    total = 0
    for part in parts:
        name = part.get_filename()
        if not name or name != part.get_param("name", name):
            raise ValueError
        data = _decoded(part)
        total += len(data)
        if total > limits.max_entry_bytes():
            raise ValueError
        yield inspection.inspect_bytes(name, data)


def parse(raw: bytes) -> provider.ParsedMail:
    """Keep only one plain body and a complete, inspected batch of named files."""
    message = provider.ParsedMail()
    issue = "invalid_headers"
    try:
        if len(raw) > max_message_bytes():
            return provider.ParsedMail(issue="oversized")
        if raw.count(b"\n") > _MAX_LINES or raw.count(b"\r") > _MAX_LINES:
            raise ValueError
        message = _routing(raw)
        if message.issue:
            return message

        issue = "invalid_body"
        root = BytesParser(policy=policy.strict.clone(message_factory=_Part)).parsebytes(raw)
        for part in root.walk():
            if part.defects or any(part[h].defects for h in _MIME_HEADERS if h in part):
                raise ValueError
            if part.get_content_disposition() not in (None, "inline", "attachment"):
                raise ValueError
            if part.is_multipart() and (
                part.is_attachment()
                or part.get_filename() is not None
                or part.get("Content-Transfer-Encoding", "").strip().lower() == "binary"
            ):
                raise ValueError
        subject = root.get("Subject")
        if subject is not None and subject.defects:
            raise ValueError
        subject = str(subject or "")
        if root.get_content_type() == "multipart/mixed":
            body_part, *attachments = root.iter_parts()
        else:
            body_part, attachments = root, []
        body = _body(body_part)
        if not provider.valid_text(subject, body):
            raise ValueError
        issue = "invalid_attachment"
        files = tuple(_files(attachments))
    except _BadAttachment:
        return replace(message, issue="invalid_attachment")
    except ValidationError, ValueError, LookupError, RecursionError, MessageError:
        return replace(message, issue=issue)
    return replace(message, subject=subject.strip(), body=body.strip(), files=files)
