"""Contact mail through the desk and outbox. Only synthetic data and in-memory email."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from django.core import mail
from django.db import connections, transaction

from attachments.inspection import inspect_bytes
from attachments.services import add_entry_with_files
from clients.models import ClientContact, ClientSite, PortalAccess
from desk import notifications, services
from desk.models import Status
from jobs import outbox
from jobs.models import Notice, NoticeStatus
from request_forms.models import FieldValue, FilledForm, RequestTemplate, TemplateField
from ticket_mail import policy, threads
from ticket_mail.models import Delivery
from ticket_mail.provider import ParsedMail
from ticket_mail.tests.test_provider import RECIPIENT, key_pair

pytestmark = pytest.mark.django_db
REPLY = "Your supply order will be ready on Tuesday."


@pytest.fixture
def mailbox(settings, category, make_user):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.TICKET_MAIL_ADDRESS = RECIPIENT
    settings.SENDGRID_PARSE_PUBLIC_KEY = key_pair()[1]
    return policy.save(
        actor=make_user("manager", "admin"),
        enabled=True,
        category=category,
        text_categories=[],
        expected_revision=0,
        reason="Enable the synthetic route.",
    )


@pytest.fixture
def ticket(agent, clinic, clinic_contact, clinic_site, category, mailbox):
    return services.create_request(
        actor=agent,
        category=category,
        subject="PRIVATE subject",
        first_entry_kind="note",
        first_entry_body="PRIVATE start",
        channel="phone",
        client=clinic,
        contact=clinic_contact,
        site=clinic_site,
    )


def reply(agent, ticket, **kwargs):
    ticket.refresh_from_db()
    return services.add_entry(
        actor=agent,
        request=ticket,
        kind="reply",
        body=REPLY,
        expected_revision=ticket.revision,
        **kwargs,
    )


def test_default_notice_sent_once_only_on_commit(
    agent, ticket, clinic_contact, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        entry = reply(agent, ticket)
        notifications.entry_added(ticket, entry)
        assert not mail.outbox
    delivery = Delivery.objects.get()
    assert delivery.entry == entry
    assert delivery.notice.status == NoticeStatus.SENT
    assert clinic_contact.email not in str(delivery.notice.data)
    assert not outbox.deliver_due()["sent"]
    (message,) = mail.outbox
    assert message.to == [clinic_contact.email]
    assert message.message()["Message-ID"] == delivery.message_id
    assert message.message()["Reply-To"] == threads.reply_address(delivery)
    assert len(message.reply_to[0].partition("@")[0]) <= 64
    assert message.message()["Auto-Submitted"] == "auto-generated"
    assert not message.attachments
    assert ticket.number in message.subject
    assert REPLY not in message.body and "PRIVATE" not in message.message().as_string()
    assert notifications.PHRASES["reply"] in message.body


def test_rolled_back_delivery_and_callback_disappear(
    agent, ticket, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        reply(agent, ticket)
        assert Delivery.objects.exists()
        transaction.set_rollback(True)
    assert not Delivery.objects.exists()
    assert not Notice.objects.exists()
    assert not mail.outbox


def test_matching_portal_coalesces_only_its_own_notice(
    agent, ticket, clinic, clinic_contact, make_user, mailbox, django_capture_on_commit_callbacks
):
    mailbox.text_categories.add(ticket.category)
    same = make_user("pat", client=clinic)
    same.email = clinic_contact.email.upper()
    same.save()
    other = make_user("other", client=clinic)
    for user in (same, other):
        PortalAccess.objects.create(
            user=user, client=clinic, contact=clinic_contact, whole_organization=True
        )
    with django_capture_on_commit_callbacks(execute=True):
        reply(agent, ticket, new_status=Status.WAITING_CLIENT)
    assert len(mail.outbox) == 2
    messages = {message.to[0]: message for message in mail.outbox}
    assert REPLY in messages[clinic_contact.email].body
    assert REPLY not in messages[other.email].body
    assert all(notifications.PHRASES["waiting_client"] in m.body for m in mail.outbox)
    assert not Notice.objects.filter(status=NoticeStatus.WAITING).exists()


def test_portal_waits_for_contact_outcome_and_falls_back(
    agent, ticket, clinic_contact, make_user, mailbox
):
    portal = make_user("portal", client=ticket.client)
    portal.email = clinic_contact.email
    portal.save()
    PortalAccess.objects.create(
        user=portal, client=ticket.client, contact=clinic_contact, whole_organization=True
    )
    mailbox.text_categories.add(ticket.category)
    reply(agent, ticket)
    fallback = Notice.objects.get(recipient=portal)
    assert outbox.attempt(fallback.pk) == "busy"
    assert mail.outbox == []
    clinic_contact.is_active = False
    clinic_contact.save()
    assert outbox.attempt(Delivery.objects.get().notice_id) == "not_sent"
    fallback.refresh_from_db()
    assert outbox.attempt(fallback.pk, now=fallback.next_attempt_at) == "sent"
    (message,) = mail.outbox
    assert REPLY not in message.body and not message.reply_to


def test_retry_keeps_message_id_and_rechecks_policy(agent, ticket, mailbox, caplog):
    mailbox.text_categories.add(ticket.category)
    reply(agent, ticket)
    delivery = Delivery.objects.get()
    with patch.object(
        mail.EmailMessage, "send", autospec=True, side_effect=TimeoutError(REPLY)
    ) as send:
        assert outbox.attempt(delivery.notice_id) == "retrying"
    attempted = send.call_args.args[0]
    assert REPLY in attempted.body
    assert REPLY not in caplog.text
    mailbox.text_categories.clear()
    assert outbox.deliver_due(delivery.notice.next_attempt_at)["sent"] == 1
    (message,) = mail.outbox
    assert REPLY not in message.body
    assert message.message()["Message-ID"] == attempted.message()["Message-ID"]
    assert message.reply_to == attempted.reply_to


@pytest.mark.parametrize(
    "change",
    [
        "address",
        "revision",
        "duplicate",
        "inactive",
        "site",
        "scope",
        "organization",
        "withdraw",
        "restricted",
        "privacy",
        "disabled",
    ],
)
def test_stale_delivery_is_dropped(agent, ticket, mailbox, clinic_contact, make_user, change):
    mailbox.text_categories.add(ticket.category)
    entry = reply(agent, ticket)
    if change == "address":
        clinic_contact.email = "another@example.invalid"
        clinic_contact.save()
    elif change == "revision":
        clinic_contact.revision += 1
        clinic_contact.save()
    elif change == "duplicate":
        ClientContact.objects.create(
            client=ticket.client, name="Duplicate", email=clinic_contact.email.upper()
        )
    elif change == "inactive":
        clinic_contact.is_active = False
        clinic_contact.save()
    elif change == "site":
        ticket.site.is_active = False
        ticket.site.save()
    elif change == "scope":
        clinic_contact.sites.add(ClientSite.objects.create(client=ticket.client, name="Elsewhere"))
    elif change == "organization":
        ticket.client.is_active = False
        ticket.client.save()
    elif change == "withdraw":
        ticket.refresh_from_db()
        services.withdraw_reply(
            actor=make_user("reviewer", "supervisor"),
            entry=entry,
            reason="Incorrect answer.",
            expected_revision=ticket.revision,
        )
    elif change == "restricted":
        ticket.category.is_restricted = True
        ticket.category.save()
    elif change == "privacy":
        ticket.category.preset = "privacy"
        ticket.category.save()
    elif change == "disabled":
        mailbox.enabled = False
        mailbox.save()
    assert outbox.attempt(Delivery.objects.get().notice_id) == "not_sent"
    assert not mail.outbox


@pytest.mark.parametrize("mode", ["current", "captured", "later_opt_in", "safe"])
def test_patient_markings_block_text_and_values_never_leave(agent, ticket, mailbox, mode):
    if mode != "later_opt_in":
        mailbox.text_categories.add(ticket.category)
    template = RequestTemplate.objects.create(category=ticket.category, key="sample", name="Sample")
    field = TemplateField.objects.create(template=template, kind="short_text", key="x", label="x")
    form = FilledForm.objects.create(
        request=ticket,
        template=template,
        template_name="Sample",
        template_key="sample",
        created_by=agent,
    )
    FieldValue.objects.create(
        filled_form=form,
        field=field,
        key="x",
        label="x",
        kind=field.kind,
        audience=field.audience,
        position=0,
        value="PRIVATE value",
        holds_patient_information=mode == "captured",
        entered_by=agent,
    )
    reply(agent, ticket)
    if mode == "current":
        field.holds_patient_information = True
        field.save()
    elif mode == "later_opt_in":
        mailbox.text_categories.add(ticket.category)
    assert outbox.deliver_due()["sent"] == 1
    (message,) = mail.outbox
    assert "PRIVATE" not in message.message().as_string()
    assert (REPLY in message.body) == (mode == "safe")


def test_thread_precedence_conflicts_and_opaque_fallback(agent, ticket):
    first = Delivery.objects.get(entry=reply(agent, ticket))
    second = Delivery.objects.get(entry=reply(agent, ticket))
    other = services.create_request(
        actor=agent,
        category=ticket.category,
        subject="Other",
        first_entry_kind="reply",
        first_entry_body="Other reply",
        channel="phone",
        client=ticket.client,
        contact=ticket.contact,
        site=ticket.site,
    )
    third = Delivery.objects.get(entry__request=other)

    def resolve(address=RECIPIENT, parent=(), refs=()):
        return threads.resolve(ParsedMail(recipient=address, in_reply_to=parent, references=refs))

    assert resolve() is None
    signed = threads.reply_address(first)
    with pytest.raises(threads.ThreadError):
        resolve(signed)
    assert outbox.deliver_due()["sent"] == 3
    assert resolve(signed) == first
    external = "<external@sender.invalid>"
    history = (first.message_id, second.message_id, external)
    assert resolve(parent=(first.message_id,), refs=history) == first
    assert resolve(parent=(external,), refs=history) == second
    assert resolve(signed, (external,)) == first
    local, host = signed.split("@")
    forged = local[:-1] + ("0" if local[-1] != "0" else "1") + "@" + host
    for args in (
        (RECIPIENT, (external,)),
        (forged, (first.message_id,)),
        (RECIPIENT, (first.message_id,), (third.message_id,)),
        (signed, (third.message_id,)),
        (signed.split("@")[0] + "@other.invalid", (first.message_id,)),
        (signed.replace("reply+", "reply+0"), (first.message_id,)),
    ):
        with pytest.raises(threads.ThreadError):
            resolve(*args)


def test_even_an_enabled_reply_contains_no_file_or_filename(agent, ticket, mailbox):
    mailbox.text_categories.add(ticket.category)
    add_entry_with_files(
        actor=agent,
        request=ticket,
        kind="reply",
        body=REPLY,
        files=[inspect_bytes("PRIVATE.csv", b"PRIVATE,other\r\n1,2\r\n")],
        expected_revision=ticket.revision,
    )
    assert ticket.attachments.exists()
    assert outbox.deliver_due()["sent"] == 1
    (message,) = mail.outbox
    assert REPLY in message.body
    assert not message.attachments
    assert "PRIVATE" not in message.message().as_string()


@pytest.mark.django_db(transaction=True)
def test_concurrent_contact_edit_defers_delivery_then_drops_it(agent, ticket, clinic_contact):
    with patch.object(outbox, "send_now"):
        reply(agent, ticket)
    notice = Delivery.objects.get().notice

    def worker():
        try:
            return outbox.attempt(notice.pk)
        finally:
            connections.close_all()

    with transaction.atomic(), ThreadPoolExecutor(max_workers=1) as pool:
        ClientContact.objects.filter(pk=clinic_contact.pk).update(is_active=False)
        assert pool.submit(worker).result(timeout=10) == "busy"
    notice.refresh_from_db()
    assert notice.attempts == 0
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "not_sent"
    assert not mail.outbox
