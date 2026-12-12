"""Synthetic wire messages from a dedicated ticket mailbox."""

from email.message import EmailMessage
from email.policy import SMTP

import pytest

from attachments import limits
from ticket_mail import mime, provider

FROM = "agent@client.example"
TO = "desk@inbound.example"
MESSAGE_ID = "<new@client.example>"
CSV = b"first,second\r\n1,2\r\n"


@pytest.fixture(autouse=True)
def _address(settings):
    settings.TICKET_MAIL_ADDRESS = TO


def message():
    mail = EmailMessage(policy=SMTP)
    mail["From"] = f"Zoë <{FROM.upper()}>"
    mail["To"] = f"Ticket desk <{TO}>"
    mail["Subject"] = "Résumé"
    mail["Message-ID"] = MESSAGE_ID
    mail.set_content("Please check.")
    return mail


def attach(mail, name="table.csv", data=CSV):
    mail.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)


def test_mailbox_headers_cannot_verify_identity_or_redirect_replies():
    mail = message()
    mail["Authentication-Results"] = "mx.example; dkim=pass; spf=pass"
    mail["Received-SPF"] = mail["SPF"] = "pass"
    mail["dkim"] = "{@client.example : pass}"
    mail["Sender"] = mail["Reply-To"] = "other@client.example"
    mail["Return-Path"] = f"<{FROM}>"
    mail["Delivered-To"] = "other@inbound.example"
    mail["Auto-Submitted"] = "no"
    assert mime.parse(mail.as_bytes()) == provider.ParsedMail(
        sender=FROM, recipient=TO, subject="Résumé", body="Please check.", message_id=MESSAGE_ID
    )


def test_reply_address_and_folded_chain():
    recipient = f"reply+{'a' * 32}.{'b' * 24}@inbound.example"
    mail = message()
    mail.replace_header("To", recipient)
    ids = tuple(f"<parent-{i}@inbound.example>" for i in range(5))
    mail["References"] = " ".join(ids)
    mail["In-Reply-To"] = ids[-1]
    parsed = mime.parse(mail.as_bytes())
    assert not parsed.issue and not parsed.verified
    assert parsed.references == ids
    assert parsed.in_reply_to == (ids[-1],)
    assert parsed.recipient == recipient


@pytest.mark.parametrize(
    ("charset", "encoding"),
    [("utf-8", "base64"), ("utf-8", "8bit"), ("iso-8859-1", "quoted-printable")],
)
def test_plain_alternative_and_named_files(charset, encoding):
    mail = message()
    mail.set_content("Déjà vu", charset=charset, cte=encoding)
    mail.add_alternative("<b>Ignored</b>", subtype="html")
    attach(mail, "café.csv")
    attach(mail, "readme.txt", b"Sample")
    parsed = mime.parse(mail.as_bytes())
    assert not parsed.issue and not parsed.verified
    assert parsed.body == "Déjà vu"
    assert [(f.name, f.data, f.content_type) for f in parsed.files] == [
        ("café.csv", CSV, "text/csv"),
        ("readme.txt", b"Sample", "text/plain"),
    ]


def test_plain_mail_without_mime_or_crlf():
    raw = f"From: {FROM}\nTo: {TO}\nMessage-ID: {MESSAGE_ID}\n\nPlease check."
    assert mime.parse(raw.encode()).body == "Please check."


@pytest.mark.parametrize(
    "field",
    ["From", "To", "Message-ID", "Subject", "Reply-To", "Sender", "In-Reply-To", "References"],
)
def test_duplicates_cannot_turn_a_reply_into_new_intake(field):
    mail = message()
    if field not in mail:
        mail[field] = MESSAGE_ID if field in ("In-Reply-To", "References") else FROM
    raw = f"{field.lower()}: {mail[field]}\r\n".encode() + mail.as_bytes()
    assert mime.parse(raw) == provider.ParsedMail(issue="invalid_headers")


@pytest.mark.parametrize(
    "line",
    [
        b"invalid",
        b"References: malformed",
        b"In-Reply-To:",
        b"Sender: a@client.example, b@client.example",
        b"Reply-To: malformed",
        b"X-Note: \x00",
        b"X-Note: " + b"x" * provider.TEXT_LIMIT,
    ],
    ids=["malformed", "references", "reply", "sender", "reply-to", "control", "size"],
)
def test_invalid_headers(line):
    assert mime.parse(line + b"\r\n" + message().as_bytes()).issue == "invalid_headers"


@pytest.mark.parametrize("field", ["From", "To", "Message-ID"])
def test_missing_routing_address_or_id(field):
    mail = message()
    del mail[field]
    assert mime.parse(mail.as_bytes()).issue == "invalid_headers"


@pytest.mark.parametrize("field", ["From", "To"])
def test_multiple_mailboxes(field):
    mail = message()
    mail.replace_header(field, f"{mail[field]}, other@client.example")
    assert mime.parse(mail.as_bytes()).issue == "invalid_headers"


@pytest.mark.parametrize(
    "header",
    [
        b"Auto-Submitted: auto-replied",
        b"Precedence: bulk",
        b"Return-Path: <>",
        b"List-Id: Example",
        b"X-Loop: yes",
        b"Content-Type: multipart/report",
    ],
)
def test_automatic_mail_is_ignored_before_processing_content(header):
    parsed = mime.parse(header + b"\r\n" + message().as_bytes())
    assert parsed.issue == "automatic" and parsed.message_id == MESSAGE_ID
    assert not parsed.body and not parsed.verified


@pytest.mark.parametrize(
    "sender", [TO, "postmaster@client.example", "mailer-daemon@client.example"]
)
def test_loop_and_bounce_senders(sender):
    mail = message()
    mail.replace_header("From", sender)
    assert mime.parse(mail.as_bytes()).issue == "automatic"


@pytest.mark.parametrize(
    ("encoding", "body"),
    [
        (b"quoted-printable", b"=not-encoded"),
        (b"base64", b"YWJj!"),
        (b"bad-encoding", b"Plain"),
        (b"binary", b"Plain"),
        (b"7bit", b"\xc3\xa9"),
        (b"8bit", b"\xff"),
        (b"7bit", b"\x00"),
        (b"7bit", b" "),
        (b"7bit", b"x" * (provider.TEXT_LIMIT + 1)),
    ],
    ids=["quoted", "base64", "unknown", "binary", "7bit", "utf8", "null", "empty", "oversize"],
)
def test_defective_or_oversize_body_does_not_retain_partial_content(encoding, body):
    headers = message().as_bytes().split(b"\r\n\r\n")[0]
    raw = headers.replace(b"7bit", encoding) + b"\r\n\r\n" + body
    parsed = mime.parse(raw)
    assert parsed.issue == "invalid_body" and not parsed.body and not parsed.files


@pytest.mark.parametrize("charset", [b"bogus", b"unicode-escape"])
def test_unknown_or_non_mail_charset(charset):
    raw = message().as_bytes().replace(b'charset="utf-8"', b'charset="' + charset + b'"')
    assert mime.parse(raw).issue == "invalid_body"


def test_html_is_not_a_fallback_and_multiple_plain_bodies_are_ambiguous():
    mail = message()
    mail.set_content("<b>Hello</b>", subtype="html")
    assert mime.parse(mail.as_bytes()).issue == "invalid_body"
    mail = message()
    mail.add_alternative("Other", subtype="plain")
    assert mime.parse(mail.as_bytes()).issue == "invalid_body"


def test_missing_boundary_nested_messages_and_duplicate_content_type_are_refused():
    mail = message()
    attach(mail)
    assert mime.parse(mail.as_bytes().rsplit(b"--", 2)[0]).issue
    nested = message()
    nested.add_attachment(mail)
    assert mime.parse(nested.as_bytes()).issue
    assert mime.parse(b"Content-Type: text/plain\r\n" + message().as_bytes()).issue


def test_no_partial_batch_if_an_attachment_fails_inspection(caplog):
    mail = message()
    attach(mail)
    attach(mail, "scan.png", b"Not an image")
    parsed = mime.parse(mail.as_bytes())
    assert parsed.issue == "invalid_attachment" and not parsed.body and not parsed.files
    assert not caplog.records


@pytest.mark.parametrize(
    "limit", ["ATTACHMENT_MAX_ENTRY_BYTES", "ATTACHMENT_MAX_FILE_BYTES", "ATTACHMENT_MAX_FILES"]
)
def test_mailbox_respects_attachment_limits(settings, limit):
    setattr(settings, limit, 1 if limit == "ATTACHMENT_MAX_FILES" else len(CSV))
    mail = message()
    attach(mail)
    assert mime.parse(mail.as_bytes()).files
    attach(mail, "more.csv", CSV + b"3,4\r\n")
    parsed = mime.parse(mail.as_bytes())
    assert parsed.issue == "invalid_attachment" and not parsed.files


def test_wire_limit_precedes_parsing(settings):
    raw = message().as_bytes()
    settings.MAX_REQUEST_BODY_BYTES = len(raw) - 1
    assert mime.parse(raw).issue == "oversized"
    settings.MAX_REQUEST_BODY_BYTES = len(raw)
    assert not mime.parse(raw).issue
    settings.MAX_REQUEST_BODY_BYTES = limits.CEILING_BYTES + 1
    assert mime.max_message_bytes() == limits.CEILING_BYTES


def test_nested_multipart_and_files_presented_as_a_body_are_refused():
    mail = message()
    mail.add_alternative("<b>Ignored</b>", subtype="html")
    mail["Content-Disposition"] = 'attachment; filename="forwarded.txt"'
    assert mime.parse(mail.as_bytes()).issue == "invalid_body"
    outer = message()
    outer.make_mixed()
    outer.attach(mail)
    assert mime.parse(outer.as_bytes()).issue


def test_too_many_lines_are_rejected_before_mime_parsing():
    raw = message().as_bytes() + b"\n" * 1_000_001
    assert mime.parse(raw).issue == "invalid_headers"


def test_conflicting_attachment_names_and_unnamed_files_are_refused():
    mail = message()
    attach(mail)
    _, file = mail.iter_parts()
    file.set_param("name", "different.csv")
    assert mime.parse(mail.as_bytes()).issue == "invalid_attachment"
    file.del_param("name")
    del file["Content-Disposition"]
    assert mime.parse(mail.as_bytes()).issue == "invalid_attachment"
