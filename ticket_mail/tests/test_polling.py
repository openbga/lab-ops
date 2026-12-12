"""Synthetic inboxes only. Exercise the real receipt, policy, and database boundaries."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Barrier

import pytest
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor

from core.models import AuditEvent
from desk.models import ServiceRequest
from jobs import runner
from jobs.models import JobOutcome, JobState
from ticket_mail import mime, policy, polling, pop3
from ticket_mail.models import HeldMessage, Mailbox, MailboxItem, PollingPosition, Receipt

pytestmark = pytest.mark.django_db

RAW = (
    b"From: pat@clinic.example.invalid\r\n"
    b"To: desk@inbound.example.invalid\r\n"
    b"Message-ID: <one@clinic.example.invalid>\r\n"
    b"Subject: Synthetic question\r\n\r\n"
    b"Where is the front desk?\r\n"
)


class Inbox:
    def __init__(self):
        self.listing = []
        self.messages = {}
        self.downloads = []

    def add(self, uid, raw=RAW, *, size=None):
        number = len(self.listing) + 1
        self.listing.append(pop3.Item(number, uid, len(raw) if size is None else size))
        self.messages[number] = raw

    def inventory(self):
        return self.listing

    def retrieve(self, item):
        self.downloads.append(item.number)
        return self.messages[item.number]


@pytest.fixture
def inbox(settings, monkeypatch, category, make_user, clinic_contact):
    box = Inbox()
    monkeypatch.setattr(pop3, "connect", lambda: nullcontext(box))
    settings.TICKET_MAIL_ADDRESS = "desk@inbound.example.invalid"
    settings.SENDGRID_PARSE_PUBLIC_KEY = ""
    settings.TICKET_MAIL_POP3_HOST = "mail.example.invalid"
    settings.TICKET_MAIL_POP3_PORT = 995
    settings.TICKET_MAIL_POP3_USERNAME = "synthetic-desk"
    settings.TICKET_MAIL_POP3_PASSWORD = "synthetic-secret"
    settings.TICKET_MAIL_POP3_CA_FILE = ""
    policy.save(
        actor=make_user("deskadmin", "admin"),
        enabled=True,
        category=category,
        text_categories=[],
        expected_revision=0,
        reason="Enable the synthetic inbox",
    )
    return box


@pytest.mark.parametrize("route", ["disabled", "other", "incomplete"])
def test_off_or_another_route_never_connects(inbox, monkeypatch, settings, route):
    monkeypatch.setattr(pop3, "connect", lambda: pytest.fail("Unexpected connection"))
    if route == "disabled":
        Mailbox.objects.update(enabled=False)
    elif route == "other":
        monkeypatch.setattr(policy, "inbound_route", lambda: "webhook")
    else:
        settings.TICKET_MAIL_POP3_PASSWORD = ""
    assert polling.run() == {}


def test_ledger_deduplicates_per_inbox_and_receipt_across_inboxes(inbox, settings):
    inbox.add("private-uid")
    inbox.add("another-uid", RAW.replace(b"front", b"side"))
    assert polling.run() == {
        "processed": 2,
        "held": 2,
        "ignored": 0,
        "oversized": 0,
        "failed": 0,
        "ambiguous": 0,
    }
    inbox.listing = [pop3.Item(1, "another-uid", len(RAW))]
    settings.TICKET_MAIL_POP3_PASSWORD = "replacement"
    assert polling.run()["processed"] == 0
    assert inbox.downloads == [1, 2]
    settings.TICKET_MAIL_POP3_USERNAME = "second-inbox"
    assert polling.run() == {}
    Mailbox.objects.update(polling_mailbox=pop3.mailbox_key(), revision=2)
    assert polling.run()["processed"] == 1
    assert inbox.downloads == [1, 2, 1]
    receipt = Receipt.objects.get()
    assert receipt.reason == "unverified_sender"
    assert receipt.heldmessage.can_release and not receipt.heldmessage.verified
    assert "front" in receipt.heldmessage.body
    assert not ServiceRequest.objects.exists()
    assert MailboxItem.objects.filter(receipt=receipt).count() == 3
    assert AuditEvent.objects.filter(action="ticket_mail.received").count() == 1
    history = str(list(MailboxItem.objects.values())) + str(list(AuditEvent.objects.values()))
    for private in ["private-uid", "another-uid", "synthetic-desk", "synthetic-secret"]:
        assert private not in history


def test_ignored_malformed_and_oversized_are_consumed_once(inbox):
    inbox.add("automatic", b"Auto-Submitted: auto-replied\r\n" + RAW)
    inbox.add("bad", b"bad headers")
    inbox.add("bad-copy", b"bad headers")
    inbox.add("big", size=mime.max_message_bytes() + 1)
    inbox.add("bigger", size=mime.max_message_bytes() + 2)
    counts = polling.run()
    assert counts["ignored"] == 1 and counts["oversized"] == 2
    assert counts["processed"] == 5 and counts["held"] == 4
    assert polling.run()["processed"] == 0
    assert inbox.downloads == [1, 2, 3]
    assert Receipt.objects.filter(reason="oversized").count() == 2
    assert Receipt.objects.filter(reason="invalid_headers").count() == 1
    assert not HeldMessage.objects.exclude(can_release=False, body="").exists()


def test_shared_uid_requires_identical_copies_and_does_not_block_later_mail(inbox):
    inbox.add("size-conflict")
    inbox.add("size-conflict", RAW + b"x")
    inbox.add("content-conflict")
    inbox.add("content-conflict", RAW.replace(b"front", b"other"))
    inbox.add("identical")
    inbox.add("identical")
    for _ in range(polling.BATCH_SIZE + 1):
        inbox.add("too-many-copies")
    inbox.add("last")
    counts = polling.run()
    assert counts["ambiguous"] == 3 and counts["processed"] == 2
    assert inbox.downloads == [3, 4, 5, 6, len(inbox.listing)]
    assert MailboxItem.objects.count() == 2 and Receipt.objects.count() == 1


@pytest.mark.parametrize("change", ["disable", "revision", "route"])
def test_policy_changed_during_retrieval_stops_before_writing(inbox, monkeypatch, change):
    inbox.add("first")
    inbox.add("second")
    retrieve = inbox.retrieve

    def changed(item):
        raw = retrieve(item)
        if change == "disable":
            Mailbox.objects.update(enabled=False)
        elif change == "revision":
            Mailbox.objects.update(revision=2)
        else:
            monkeypatch.setattr(policy, "inbound_route", lambda: "webhook")
        return raw

    monkeypatch.setattr(inbox, "retrieve", changed)
    assert polling.run()["processed"] == 0
    assert inbox.downloads == [1]
    assert not Receipt.objects.exists() and not MailboxItem.objects.exists()


def test_only_unseen_items_count_towards_batch_and_deadline(inbox, monkeypatch):
    for number in range(polling.BATCH_SIZE + 2):
        inbox.add(str(number))
    assert polling.run()["processed"] == polling.BATCH_SIZE
    ticks = iter([0, 1, polling.BUDGET_SECONDS])
    monkeypatch.setattr(polling, "monotonic", lambda: next(ticks))
    assert polling.run()["processed"] == 1
    assert inbox.downloads == list(range(1, polling.BATCH_SIZE + 2))


def test_failed_item_retries_without_blocking_later_mail(inbox, monkeypatch):
    inbox.add("first")
    inbox.add("second")
    retrieve = inbox.retrieve

    def refused(item):
        if item.number == 1:
            raise pop3.ItemError
        return retrieve(item)

    with monkeypatch.context() as patch:
        patch.setattr(inbox, "retrieve", refused)
        counts = polling.run()
        assert counts["failed"] == counts["processed"] == 1
        with pytest.raises(polling.MailboxPollFailed):
            polling.run()
    assert polling.run()["processed"] == 1
    assert inbox.downloads == [2, 1]


def test_session_failure_keeps_committed_items_and_stops(inbox, monkeypatch):
    inbox.add("first")
    inbox.add("second")
    inbox.add("third")
    retrieve = inbox.retrieve

    def disconnected(item):
        if item.number == 2:
            raise pop3.PollError
        return retrieve(item)

    with monkeypatch.context() as patch:
        patch.setattr(inbox, "retrieve", disconnected)
        with pytest.raises(pop3.PollError):
            polling.run()
        assert inbox.downloads == [1]
        assert MailboxItem.objects.count() == 1
    assert polling.run()["processed"] == 2
    assert inbox.downloads == [1, 3, 2]


def test_repeated_disconnect_resumes_after_uid_even_when_renumbered(inbox, monkeypatch):
    inbox.add("old")
    inbox.add("broken", RAW.replace(b"one@", b"two@"))
    inbox.add("later", RAW.replace(b"one@", b"three@"))
    retrieve = inbox.retrieve

    def disconnected(item):
        if item.uid == "broken":
            raise pop3.PollError
        return retrieve(item)

    with monkeypatch.context() as patch:
        patch.setattr(inbox, "retrieve", disconnected)
        with pytest.raises(pop3.PollError):
            polling.run()
        assert inbox.downloads == [1]
        # The server expires the oldest message and numbers the remaining mail anew.
        inbox.listing.clear()
        inbox.add("broken", RAW.replace(b"one@", b"two@"))
        inbox.add("later", RAW.replace(b"one@", b"three@"))
        inbox.add("new", RAW.replace(b"one@", b"four@"))
        with pytest.raises(pop3.PollError):
            polling.run()
        assert inbox.downloads == [1, 2, 3]
        assert MailboxItem.objects.count() == Receipt.objects.count() == 3
    assert polling.run()["processed"] == 1
    assert polling.run()["processed"] == 0
    assert inbox.downloads == [1, 2, 3, 1]
    assert MailboxItem.objects.count() == Receipt.objects.count() == 4
    assert AuditEvent.objects.filter(action="ticket_mail.received").count() == 4


def test_expired_position_and_mailbox_change_still_start_at_first_unseen(
    inbox, monkeypatch, settings
):
    inbox.add("original-uid")

    def interrupted(item):
        raise pop3.PollError

    with monkeypatch.context() as patch:
        patch.setattr(inbox, "retrieve", interrupted)
        with pytest.raises(pop3.PollError):
            polling.run()
    marker = PollingPosition.objects.get()
    assert marker.mailbox_key == pop3.mailbox_key()
    assert "original-uid" not in marker.after_key
    assert not MailboxItem.objects.exists()

    # A different mailbox can reuse the server's UIDLs. Its first run starts at the front.
    settings.TICKET_MAIL_POP3_USERNAME = "new-inbox"
    Mailbox.objects.update(polling_mailbox=pop3.mailbox_key(), revision=2)
    inbox.add("second")
    assert polling.run()["processed"] == 2
    assert inbox.downloads == [1, 2]

    # Returning to the first inbox after the server expired the marker loses no work.
    settings.TICKET_MAIL_POP3_USERNAME = "synthetic-desk"
    Mailbox.objects.update(polling_mailbox=pop3.mailbox_key(), revision=3)
    inbox.listing.clear()
    inbox.add("replacement")
    assert polling.run()["processed"] == 1
    assert inbox.downloads == [1, 2, 1]
    assert MailboxItem.objects.count() == 3


def test_slow_ambiguous_copies_leave_time_for_later_mail_on_next_run(inbox, monkeypatch):
    inbox.add("conflict")
    inbox.add("conflict", RAW.replace(b"front", b"other"))
    inbox.add("later")
    clock = 0
    retrieve = inbox.retrieve

    def slow_copy(item):
        nonlocal clock
        if item.number == 2:
            clock += polling.BUDGET_SECONDS
        return retrieve(item)

    monkeypatch.setattr(polling, "monotonic", lambda: clock)
    monkeypatch.setattr(inbox, "retrieve", slow_copy)
    first = polling.run()
    assert first["ambiguous"] == 1 and first["processed"] == 0
    second = polling.run()
    assert second["ambiguous"] == second["processed"] == 1
    assert inbox.downloads == [1, 2, 3, 1, 2]
    assert MailboxItem.objects.count() == Receipt.objects.count() == 1


def test_slow_inventory_fails_only_for_unseen_mail(inbox, monkeypatch):
    inbox.add("seen")
    assert polling.run()["processed"] == 1
    clock = 0

    def slow_inventory():
        nonlocal clock
        clock += polling.BUDGET_SECONDS
        return inbox.listing

    monkeypatch.setattr(polling, "monotonic", lambda: clock)
    monkeypatch.setattr(inbox, "inventory", slow_inventory)
    assert polling.run()["processed"] == 0
    inbox.add("unseen")
    (result,) = runner.run(only=["poll_ticket_mail"])
    assert result.outcome == JobOutcome.FAILED
    assert result.error == "MailboxPollFailed"
    state = JobState.objects.get(name=result.name)
    assert state.last_outcome == JobOutcome.FAILED and not state.last_counts
    assert inbox.downloads == [1]
    assert MailboxItem.objects.count() == 1


def test_position_migration_round_trip_preserves_consumed_items(inbox):
    inbox.add("already-recorded")
    assert polling.run()["processed"] == 1
    item = MailboxItem.objects.get()
    PollingPosition.objects.create(mailbox_key=pop3.mailbox_key(), after_key=item.key)

    MigrationExecutor(connection).migrate([("ticket_mail", "0002_mailboxitem")])
    MigrationExecutor(connection).migrate([("ticket_mail", "0003_pollingposition")])
    assert not PollingPosition.objects.exists()
    assert MailboxItem.objects.get().receipt_id == item.receipt_id
    assert polling.run()["processed"] == 0
    assert inbox.downloads == [1]


def test_ledger_and_intake_commit_together_and_history_is_immutable(inbox, monkeypatch):
    inbox.add("first")
    create = MailboxItem.objects.create

    def failed_write(**kwargs):
        create(**kwargs)
        raise RuntimeError("private details")

    with monkeypatch.context() as patch:
        patch.setattr(MailboxItem.objects, "create", failed_write)
        with pytest.raises(polling.MailboxPollFailed) as error:
            polling.run()
        assert "private" not in str(error.value)
        assert not MailboxItem.objects.exists() and not Receipt.objects.exists()
        assert not AuditEvent.objects.filter(action="ticket_mail.received").exists()
    assert polling.run()["processed"] == 1
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        MailboxItem.objects.update(key="0" * 64)
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        MailboxItem.objects.all().delete()


@pytest.mark.parametrize("saved", ["binding", "item"])
def test_reversing_migration_cannot_discard_mailbox_settings_or_history(saved):
    if saved == "binding":
        Mailbox.objects.create(polling_mailbox="a" * 64)
    else:
        receipt = Receipt.objects.create(fingerprint="a" * 64, outcome="ignored")
        MailboxItem.objects.create(key="b" * 64, receipt=receipt)
    with pytest.raises(DatabaseError, match="Cannot discard ticket mailbox history"):
        MigrationExecutor(connection).migrate([("ticket_mail", "0001_initial")])


@pytest.mark.django_db(transaction=True)
def test_parallel_polls_retrieve_outside_transactions_and_commit_once(inbox, monkeypatch):
    inbox.add("shared")
    gate = Barrier(2, timeout=10)

    def retrieve(item):
        assert not connection.in_atomic_block
        index = gate.wait()
        return RAW.replace(b"one@", f"copy{index}@".encode())

    def run():
        try:
            return polling.run()["processed"]
        finally:
            connections.close_all()

    monkeypatch.setattr(inbox, "retrieve", retrieve)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run) for _ in range(2)]
        assert sorted(f.result(timeout=30) for f in futures) == [0, 1]
    assert MailboxItem.objects.count() == Receipt.objects.count() == 1
    assert AuditEvent.objects.filter(action="ticket_mail.received").count() == 1
