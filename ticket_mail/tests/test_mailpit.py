"""Opt in with TEST_MAILPIT=1 and a local Mailpit binary. Never use a running inbox."""

import os
import secrets
import shutil
import smtplib
import socket
import subprocess
import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from ipaddress import ip_address

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.contrib.auth.models import Permission

from desk.models import ServiceRequest
from jobs import outbox, runner
from jobs.models import JobOutcome
from ticket_mail import policy, pop3, review, threads
from ticket_mail.models import Delivery, HeldMessage, MailboxItem, Receipt
from ticket_mail.tests.test_outbound import reply

HOST = "127.0.0.1"
pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(os.environ.get("TEST_MAILPIT") != "1", reason="Requires local Mailpit"),
]


def _certificate(folder):
    private = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, HOST)])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(minutes=10))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ip_address(HOST))]), critical=False
        )
        .sign(private, hashes.SHA256())
    )
    cert, key = folder / "server.pem", folder / "key.pem"
    key.touch(mode=0o600)
    key.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    return cert, key


@pytest.fixture
def mailpit(tmp_path, settings):
    binary = shutil.which("mailpit")
    assert binary, "Install Mailpit or unset TEST_MAILPIT."
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(3)]
        for listener in sockets:
            listener.bind((HOST, 0))
        web, smtp, pop = (listener.getsockname()[1] for listener in sockets)
    cert, key = _certificate(tmp_path)
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.TICKET_MAIL_ADDRESS = "desk@inbound.example.invalid"
    settings.SENDGRID_PARSE_PUBLIC_KEY = ""
    settings.TICKET_MAIL_POP3_HOST = HOST
    settings.TICKET_MAIL_POP3_PORT = pop
    settings.TICKET_MAIL_POP3_USERNAME = "mailpit"
    settings.TICKET_MAIL_POP3_PASSWORD = secrets.token_hex(24)
    settings.TICKET_MAIL_POP3_CA_FILE = str(cert)
    auth = tmp_path / "pop3-auth"
    auth.touch(mode=0o600)
    auth.write_text(f"mailpit:{settings.TICKET_MAIL_POP3_PASSWORD}\n")
    # Do not inherit any forwarding, relay, storage or listener configuration.
    with subprocess.Popen(
        [
            binary,
            "--disable-version-check",
            "--quiet",
            "--listen",
            f"{HOST}:{web}",
            "--smtp",
            f"{HOST}:{smtp}",
            "--pop3",
            f"{HOST}:{pop}",
            "--pop3-auth-file",
            auth,
            "--pop3-tls-cert",
            cert,
            "--pop3-tls-key",
            key,
        ],
        env={"HOME": str(tmp_path), "TMPDIR": str(tmp_path)},
        cwd=tmp_path,
    ) as server:
        try:
            deadline = time.monotonic() + 10
            while True:
                assert server.poll() is None, "The isolated Mailpit server exited."
                try:
                    with pop3.connect() as inbox:
                        assert inbox.inventory() == []
                    break
                except pop3.PollError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            with smtplib.SMTP(HOST, smtp, timeout=5) as client:
                yield client
        finally:
            server.terminate()


def test_smtp_to_tls_mailbox_to_reviewed_ticket(
    mailpit, settings, make_user, category, clinic_contact, agent
):
    policy.save(
        actor=make_user("mail-admin", "admin"),
        enabled=True,
        category=category,
        text_categories=[],
        expected_revision=0,
        reason="Enable isolated test mailbox.",
    )
    message = EmailMessage()
    message["From"] = clinic_contact.email
    message["To"] = settings.TICKET_MAIL_ADDRESS
    message["Message-ID"] = "<original@clinic.example.invalid>"
    message["Subject"] = "Example pickup"
    message["Authentication-Results"] = "example.invalid; spf=pass; dkim=pass"
    message.set_content("Where is the pickup desk?\n.Second line.")
    message.add_attachment(b"Synthetic file", maintype="text", subtype="plain", filename="note.txt")
    mailpit.send_message(message)
    (result,) = runner.run(only=["poll_ticket_mail"])
    assert result.outcome == JobOutcome.SUCCEEDED and result.counts["held"] == 1
    assert not ServiceRequest.objects.exists()
    held = HeldMessage.objects.get()
    assert held.receipt.reason == "unverified_sender" and held.can_release
    assert ".Second line." in held.body
    supervisor = make_user("mail-review", "supervisor")
    supervisor.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )
    ticket = review.decide(
        actor=supervisor, pk=held.pk, release=True, reason="Confirmed with the recorded contact."
    ).ticket
    assert ticket.contact == clinic_contact
    assert bytes(ticket.attachments.get().blob.data) == b"Synthetic file"
    (again,) = runner.run(only=["poll_ticket_mail"])
    assert again.outcome == JobOutcome.SUCCEEDED and again.counts["processed"] == 0
    assert (
        MailboxItem.objects.count()
        == Receipt.objects.count()
        == ServiceRequest.objects.count()
        == 1
    )
    with pop3.connect() as inbox:
        assert len(inbox.inventory()) == 1

    # An answer to the signed reply address must remain on the same ticket.
    sent = Delivery.objects.get(entry=reply(agent, ticket))
    assert outbox.deliver_due()["sent"] == 1
    follow_up = EmailMessage()
    follow_up["From"] = clinic_contact.email
    follow_up["To"] = threads.reply_address(sent)
    follow_up["Message-ID"] = "<followup@clinic.example.invalid>"
    follow_up["In-Reply-To"] = sent.message_id
    follow_up["Subject"] = "Re: Example pickup"
    follow_up.set_content("The main desk works.")
    mailpit.send_message(follow_up)
    (result,) = runner.run(only=["poll_ticket_mail"])
    assert result.outcome == JobOutcome.SUCCEEDED and result.counts["held"] == 1
    answer = review.pending(supervisor).get()
    assert answer.thread_reference == sent.reference
    decision = review.decide(
        actor=supervisor, pk=answer.pk, release=True, reason="Confirmed the follow-up by phone."
    )
    assert decision.ticket == ticket and ServiceRequest.objects.count() == 1
    assert ticket.entries.filter(body="The main desk works.").exists()
