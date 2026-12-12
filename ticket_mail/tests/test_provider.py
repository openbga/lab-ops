"""Synthetic default Inbound Parse posts. Keys exist only for a single test."""

import base64
import hashlib
import json
import time
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import OperationalError
from django.test import Client
from django.test.client import encode_multipart

from ticket_mail import provider

URL = "/api/v1/mail/receive/"
BOUNDARY = "SyntheticBoundary"
CONTENT_TYPE = f"multipart/form-data; boundary={BOUNDARY}"
SIGNATURE = "HTTP_X_TWILIO_EMAIL_EVENT_WEBHOOK_SIGNATURE"
TIMESTAMP = "HTTP_X_TWILIO_EMAIL_EVENT_WEBHOOK_TIMESTAMP"
SENDER = "agent@client.example"
RECIPIENT = "desk@inbound.example"
TEXT = "Please check the synthetic request."
FILE = b"first,second\r\n1,2\r\n"


def _encode(public):
    der = public.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return base64.b64encode(der).decode()


def key_pair():
    key = ec.generate_private_key(ec.SECP256R1())
    return key, _encode(key.public_key())


def fields(sender=SENDER, recipient=RECIPIENT, message_id="<new@client.example>", extra_headers=""):
    return {
        "headers": (
            f"From: Sender Name <{sender}>\r\n"
            f"To: {recipient}\r\n"
            f"Message-ID: {message_id}\r\n"
            f"Subject: Help\r\n{extra_headers}"
        ),
        "to": recipient,
        "from": f"Sender Name <{sender}>",
        "envelope": json.dumps({"from": sender, "to": [recipient]}),
        "SPF": "pass",
        "dkim": "{@" + sender.split("@")[1] + " : pass}",
        "subject": "Help",
        "text": TEXT,
        "html": "<b>Ignored</b>",
        "attachments": "0",
    }


def payload(
    sender=SENDER,
    recipient=RECIPIENT,
    message_id="<new@client.example>",
    extra_headers="",
    **overrides,
):
    data = fields(sender, recipient, message_id, extra_headers)
    return encode_multipart(BOUNDARY, data | overrides)


def post(client, key, raw, *, timestamp=None, **kwargs):
    timestamp = str(int(time.time()) if timestamp is None else timestamp)
    signature = key.sign(timestamp.encode() + raw, ec.ECDSA(hashes.SHA256()))
    options = {
        TIMESTAMP: timestamp,
        SIGNATURE: base64.b64encode(signature).decode(),
        "content_type": CONTENT_TYPE,
        "secure": True,
    }
    return client.post(URL, raw, **(options | kwargs))


@pytest.fixture(autouse=True)
def _address(settings):
    settings.TICKET_MAIL_ADDRESS = RECIPIENT


def test_only_encoded_ec_public_key_accepted():
    _, public = key_pair()
    assert provider.valid_public_key(public)
    assert not provider.valid_public_key(public + "!")
    assert not provider.valid_public_key("")
    assert not provider.valid_public_key(_encode(ed25519.Ed25519PrivateKey.generate().public_key()))


@pytest.mark.parametrize(
    "value",
    [
        f"<{SENDER}",
        f"{SENDER},",
        f"{SENDER}, {SENDER}",
        f"Label\nTo: {SENDER}",
        "agent@ client.example",
        f"Group: {SENDER};",
    ],
)
def test_repaired_or_ambiguous_addresses_cannot_identify_a_contact(value):
    assert provider.address(value) == ""
    assert provider.address(value, bare=True) == ""


def test_canonical_header_identity_and_reply_chain():
    recipient = f"reply+{'a' * 32}.{'b' * 24}@inbound.example"
    data = fields(
        SENDER.upper(),
        recipient,
        extra_headers=(
            "References: <first@client.example>\r\n\t<second@client.example>\r\n"
            "In-Reply-To: <second@client.example>\r\nAuto-Submitted: no\r\n"
        ),
    )
    message = provider.parse(data, {})
    assert message.verified and not message.issue
    assert message.sender == SENDER
    assert message.recipient == recipient
    assert message.message_id == "<new@client.example>"
    assert message.in_reply_to == ("<second@client.example>",)
    assert message.references == ("<first@client.example>", "<second@client.example>")
    assert message.subject == "Help"
    assert message.body == TEXT


@pytest.mark.parametrize(
    "changed",
    [
        {"from": "second@client.example"},
        {"envelope": json.dumps({"to": [RECIPIENT], "from": "second@client.example"})},
        {"SPF": ""},
        {"SPF": "softfail"},
        {"dkim": ""},
        {"dkim": "{@client.example : fail}"},
        {"dkim": "{@other.client.example : pass}"},
        {"dkim": "pass"},
        {"dkim": "{@client.example : pass} trailing"},
    ],
)
def test_provider_evidence_must_agree_with_sender(changed):
    data = fields(extra_headers="Authentication-Results: mx.example; dkim=pass; spf=pass\r\n")
    message = provider.parse(data | changed, {})
    assert not message.verified
    assert not message.issue
    assert message.sender == SENDER


@pytest.mark.parametrize(
    "extra",
    [
        "Sender: other@client.example",
        "Reply-To: other@client.example",
    ],
)
def test_disagreeing_reply_address_needs_independent_verification(extra):
    assert not provider.parse(fields(extra_headers=extra), {}).verified


@pytest.mark.parametrize(
    "changed",
    [
        {"to": "other@inbound.example"},
        {"envelope": json.dumps({"to": [RECIPIENT, RECIPIENT], "from": SENDER})},
        {"envelope": '{"to":[],"to":["desk@inbound.example"]}'},
        {"envelope": "{"},
        {"email": "Unexpected raw MIME"},
        {"headers": "From: agent@client.example"},
        {"headers": fields(message_id="not-an-id")["headers"]},
        {"headers": fields(extra_headers="From: second@client.example")["headers"]},
        {"headers": fields(extra_headers="Message-ID: <second@client.example>")["headers"]},
        {"headers": fields(extra_headers="References: unrelated")["headers"]},
        {"headers": fields(extra_headers="In-Reply-To: ")["headers"]},
    ],
)
def test_bad_routing_can_never_turn_a_reply_into_new_intake(changed):
    message = provider.parse(fields() | changed, {})
    assert message.issue == "invalid_headers"
    assert not message.verified and not message.body


@pytest.mark.parametrize(
    "extra",
    [
        "Auto-Submitted: auto-replied",
        "Return-Path: <>",
        "X-Autoreply: yes",
        "List-Id: Test",
        "Precedence: bulk",
        "Content-Type: multipart/report",
        "X-Loop: yes",
    ],
)
def test_automatic_messages_are_ignored(extra):
    assert provider.parse(fields(extra_headers=extra), {}).issue == "automatic"


def test_null_return_path_or_own_domain_is_ignored():
    data = fields() | {"envelope": json.dumps({"from": "", "to": [RECIPIENT]})}
    assert provider.parse(data, {}).issue == "automatic"
    assert provider.parse(fields(sender=RECIPIENT), {}).issue == "automatic"


@pytest.mark.parametrize(
    "changed",
    [
        {"text": ""},
        {"text": "NUL\0"},
        {"text": "\ufffd"},
        {"subject": "two\nlines"},
        {"text": "é" * (provider.TEXT_LIMIT // 2 + 1)},
        {"subject": "a" * 999},
    ],
)
def test_html_is_never_a_fallback_for_unusable_text(changed):
    message = provider.parse(fields() | changed, {})
    assert message.issue == "invalid_body"
    assert not message.body and not message.files


@pytest.fixture
def channel(settings, monkeypatch):
    from ticket_mail import intake, policy

    key, settings.SENDGRID_PARSE_PUBLIC_KEY = key_pair()
    receiver = Mock()
    monkeypatch.setattr(policy, "active", lambda: True)
    monkeypatch.setattr(intake, "receive", receiver)
    return Client(enforce_csrf_checks=True), key, receiver


def with_file():
    return payload(
        attachments="1",
        attachment1=SimpleUploadedFile("table.csv", FILE),
        **{
            "attachment-info": json.dumps(
                {"attachment1": {"filename": "table.csv", "type": "text/csv"}}
            )
        },
    )


def test_signed_file_post_reaches_intake_once(channel, settings):
    client, key, receiver = channel
    settings.FILE_UPLOAD_MAX_MEMORY_SIZE = 1
    raw = with_file()
    client.cookies[settings.SESSION_COOKIE_NAME] = "ignored"
    response = post(client, key, raw)
    assert response.status_code == 204
    assert "no-store" in response["Cache-Control"]
    assert not response.cookies and not response.content
    receiver.assert_called_once()
    assert receiver.call_args.kwargs == {"raw_digest": hashlib.sha256(raw).hexdigest()}
    message = receiver.call_args.args[0]
    assert message.verified and message.body == TEXT
    (file,) = message.files
    assert file.data == FILE and file.name == "table.csv"


def test_signature_covers_timestamp_text_and_file_before_parsing(channel, monkeypatch):
    client, key, receiver = channel
    parser = Mock()
    monkeypatch.setattr(provider, "parse", parser)
    now = int(time.time())
    raw = with_file()
    for changed in (raw.replace(FILE, b"other"), raw.replace(TEXT.encode(), b"other"), raw):
        timestamp = str(now if changed != raw else now - 1)
        signature = key.sign(timestamp.encode() + changed, ec.ECDSA(hashes.SHA256()))
        bad = {SIGNATURE: base64.b64encode(signature).decode()}
        assert post(client, key, raw, timestamp=now, **bad).status_code == 401
    assert post(client, key, raw, **{SIGNATURE: ""}).status_code == 401
    assert post(client, key, raw, **{TIMESTAMP: "no"}).status_code == 401
    for wrong_time in (now - 400, now + 400):
        assert post(client, key, raw, timestamp=wrong_time).status_code == 401
    assert post(client, key_pair()[0], raw).status_code == 401
    parser.assert_not_called()
    receiver.assert_not_called()


def test_machine_boundary_and_disabled_channel(channel, settings, monkeypatch):
    client, key, receiver = channel
    raw = payload()
    assert client.get(URL, secure=True).status_code == 405
    assert post(client, key, raw, secure=False).status_code == 400
    assert post(client, key, raw, QUERY_STRING="extra=1").status_code == 400
    settings.MAX_REQUEST_BODY_BYTES = len(raw) - 1
    assert post(client, key, raw).status_code == 413
    settings.MAX_REQUEST_BODY_BYTES = len(raw)
    monkeypatch.setattr("ticket_mail.policy.active", lambda: None)
    assert post(client, key, raw).status_code == 404
    receiver.assert_not_called()


def test_unsigned_multipart_parameters_cannot_reinterpret_signed_bytes(channel):
    client, key, receiver = channel
    raw = payload(text="--subpart\r\ncontent\r\n--subpart--")
    assert (
        post(client, key, raw, content_type="multipart/form-data; boundary=subpart").status_code
        == 400
    )
    assert post(client, key, raw[:-5]).status_code == 400
    for content_type in (
        "application/json",
        CONTENT_TYPE + "; charset=utf-16",
        CONTENT_TYPE + "; boundary=subpart",
    ):
        assert post(client, key, raw, content_type=content_type).status_code == 415
    receiver.assert_not_called()


def test_duplicate_multipart_fields_are_held(channel):
    client, key, receiver = channel
    assert post(client, key, payload(SPF=["pass", "fail"])).status_code == 204
    assert receiver.call_args.args[0].issue == "invalid_headers"


def test_inspection_failure_or_count_mismatch_holds_whole_batch(channel):
    client, key, receiver = channel
    for raw in (
        payload(attachments="1"),
        payload(attachment1="file content without a filename"),
        payload(**{"attachment-info": '{"attachment1": {}}'}),
        payload(
            attachments="2",
            attachment1=SimpleUploadedFile("table.csv", FILE),
            attachment2=SimpleUploadedFile("scan.png", b"wrong content"),
        ),
        payload(attachments="1", other=SimpleUploadedFile("table.csv", FILE)),
    ):
        assert post(client, key, raw).status_code == 204
        message = receiver.call_args.args[0]
        assert message.issue == "invalid_attachment"
        assert not message.files and not message.body


@pytest.mark.parametrize(
    "limit", ["ATTACHMENT_MAX_ENTRY_BYTES", "ATTACHMENT_MAX_FILE_BYTES", "ATTACHMENT_MAX_FILES"]
)
def test_upload_limits_also_apply_to_signed_mail(channel, settings, limit):
    client, key, receiver = channel
    setattr(settings, limit, 0)
    assert post(client, key, with_file()).status_code == 204
    assert receiver.call_args.args[0].issue == "invalid_attachment"


def test_intake_failure_exposes_no_mail(channel, caplog):
    client, key, receiver = channel
    receiver.side_effect = OperationalError(TEXT)
    response = post(client, key, with_file())
    assert response.status_code == 503
    for marker in (TEXT, "table.csv", SENDER):
        assert marker not in caplog.text and marker.encode() not in response.content


@pytest.mark.django_db
def test_signed_delivery_retries_after_rollback_then_deduplicates(client, settings, monkeypatch):
    from django.contrib.auth.models import Group

    from accounts.models import User
    from attachments.models import Attachment
    from clients.models import Client as Organization
    from clients.models import ClientContact
    from core.models import AuditEvent
    from desk.models import EntryKind, ServiceRequest
    from taxonomy.models import RequestCategory
    from ticket_mail import intake, policy
    from ticket_mail.models import Receipt

    key, settings.SENDGRID_PARSE_PUBLIC_KEY = key_pair()
    raw = with_file()
    assert post(client, key, raw).status_code == 404
    assert not Receipt.objects.exists()
    admin = User.objects.create_user("mail_admin", "admin@lab.example")
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    category = RequestCategory.objects.create(
        name="Delivery questions",
        key="delivery",
        client_may_raise=True,
        parent=RequestCategory.objects.create(key="help", name="Help"),
    )
    policy.save(
        actor=admin,
        enabled=True,
        category=category,
        text_categories=[],
        expected_revision=0,
        reason="Open synthetic mail intake",
    )
    contact = ClientContact.objects.create(
        client=Organization.objects.create(name="Example Clinic"), name="Agent", email=SENDER
    )

    # Fail after constructing the ticket and receipt but before committing their audit.
    with monkeypatch.context() as patch:
        failing_audit = Mock(side_effect=OperationalError(TEXT))
        patch.setattr(intake, "record_event", failing_audit)
        assert post(client, key, raw).status_code == 503
        failing_audit.assert_called_once()
    assert not ServiceRequest.objects.exists()
    assert not Attachment.objects.exists()
    assert not Receipt.objects.exists()

    assert post(client, key, raw).status_code == 204
    assert (
        post(client, key, raw.replace(TEXT.encode(), b"Retry of the same Message-ID")).status_code
        == 204
    )
    ticket = ServiceRequest.objects.get()
    receipt = Receipt.objects.get()
    assert receipt.outcome == "delivered" and receipt.ticket == ticket
    assert ticket.contact == contact and ticket.category == category
    entry = ticket.entries.get(kind=EntryKind.REPLY)
    assert entry.body == TEXT and bytes(entry.attachments.get().blob.data) == FILE
    assert AuditEvent.objects.filter(action="ticket_mail.received").count() == 1
