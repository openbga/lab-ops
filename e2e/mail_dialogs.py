"""Synthetic browser data for ticket email forms. No webhook or transport is contacted."""

import base64

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.db import connection
from django.urls import reverse

MAILBOX = "desk@inbound.example.test"
SENDER = "operator@clinic.example.test"
SUBJECT = "Synthetic specimen pickup question"
BODY = (
    "Synthetic message. When is the example pickup?\n\n"
    "The example manifest lists " + "DEMO0123456789" * 17
)


def configured_deployment(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.TICKET_MAIL_ADDRESS = MAILBOX
    key = ec.generate_private_key(ec.SECP256R1()).public_key()
    settings.SENDGRID_PARSE_PUBLIC_KEY = base64.b64encode(
        key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    ).decode("ascii")


def seed_mail_pages(settings, monkeypatch):
    from accounts.models import User
    from clients.models import Client, ClientContact
    from core import demo
    from taxonomy.models import RequestCategory
    from ticket_mail import intake, policy
    from ticket_mail.models import HeldMessage
    from ticket_mail.provider import ParsedMail

    assert connection.settings_dict["NAME"].startswith("test_")
    configured_deployment(settings)
    # The browser's fixture shares the demo roles and styles. Represent a non-demo
    # deployment only in this isolated test process so the real review service may run.
    monkeypatch.setattr(demo, "is_sealed", lambda lab: False)
    group = RequestCategory.objects.create(key="example-mail", name="Example email")
    leaf = RequestCategory.objects.create(
        key="example-email-pickup", name="Example email pickup", parent=group, client_may_raise=True
    )
    contact = ClientContact.objects.create(
        client=Client.objects.get(account_number="EXCLIN"), name="Synthetic contact", email=SENDER
    )
    policy.save(
        actor=User.objects.get(username="demo_admin"),
        enabled=True,
        category=leaf,
        text_categories=[],
        expected_revision=0,
        reason="Synthetic browser setup.",
    )
    receipt = intake.receive(
        ParsedMail(
            sender=contact.email,
            recipient=MAILBOX,
            message_id="<synthetic-browser@clinic.example.test>",
            subject=SUBJECT,
            body=BODY,
        ),
        raw_digest="0" * 64,
    )
    message = HeldMessage.objects.get(receipt=receipt)
    assert message.can_release
    return message


def mail_surfaces(settings, monkeypatch):
    message = seed_mail_pages(settings, monkeypatch)
    return {
        "demo_admin": {"ticket_mail:edit": reverse("ticket_mail:edit")},
        "demo_supervisor": {
            name: reverse(name, args=[message.pk])
            for name in ("ticket_mail:release", "ticket_mail:dismiss")
        },
    }
