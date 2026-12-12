"""Read a POP3 inbox in short batches. Only a committed receipt consumes a mailbox item."""

from dataclasses import replace
from hashlib import sha256
from time import monotonic

from django.db import connection, transaction

from . import intake, mime, policy, pop3
from .models import MailboxItem, PollingPosition, Receipt
from .provider import ParsedMail

BATCH_SIZE = 10
BUDGET_SECONDS = 20
ITEM_GATE = 19580


class MailboxPollFailed(Exception):
    """The poll could not start on waiting mail or all retryable items failed."""


class _PolicyChanged(Exception):
    """End this run without consuming any more items."""


def _unseen(items, mailbox):
    # POP3 numbers are temporary. UIDLs are stable only within the same mailbox.
    groups = {}
    for item in items:
        key = sha256(f"{mailbox}\0{item.uid}".encode()).hexdigest()
        groups.setdefault(key, []).append(item)
    seen = set(MailboxItem.objects.filter(key__in=groups).values_list("key", flat=True))
    if len(seen) == len(groups):
        return []
    # Resume after the last attempted UIDL, even if its download lost the connection.
    # Wrap once so an interrupted message is still eligible. The server may renumber
    # items between sessions or expire the marker, in which case start at the front.
    position = PollingPosition.objects.filter(pk=mailbox).first()
    order = list(groups)
    if position and position.after_key in groups:
        start = order.index(position.after_key) + 1
        order = order[start:] + order[:start]
    return [(key, groups[key]) for key in order if key not in seen]


@transaction.atomic
def _resume_after(mailbox, key):
    # Do not change configuration, acknowledge a message or hold a transaction during I/O.
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '5s'")
    PollingPosition.objects.update_or_create(pk=mailbox, defaults={"after_key": key})


@transaction.atomic
def _record(key, revision, message, raw_digest):
    # Serialize even a first insert. Receipt deduplication uses a different identity:
    # two UIDLs may contain the same message, or two workers may see a reused UIDL.
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '5s'")
        cursor.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", [ITEM_GATE, key])
    if MailboxItem.objects.filter(key=key).exists():
        return None
    if policy.inbound_route() != "pop3":
        raise _PolicyChanged
    receipt = intake.receive(message, raw_digest=raw_digest, expected_revision=revision)
    if receipt is None:
        raise _PolicyChanged
    MailboxItem.objects.create(key=key, receipt=receipt)
    return receipt


def _read(inbox, key, copies):
    # Identical copies can share a UIDL. Never guess between conflicting copies.
    item = copies[0]
    if any(other.size != item.size for other in copies):
        return None
    if item.size > mime.max_message_bytes():
        return ParsedMail(issue="oversized"), key
    if len(copies) > BATCH_SIZE:
        return None
    raw = inbox.retrieve(item)
    if any(inbox.retrieve(other) != raw for other in copies[1:]):
        return None
    # This transport cannot vouch for the sender, regardless of message headers.
    return replace(mime.parse(raw), verified=False), sha256(raw).hexdigest()


def _poll(inbox, revision, deadline):
    counts = dict(processed=0, held=0, ignored=0, oversized=0, failed=0, ambiguous=0)
    mailbox = pop3.mailbox_key()
    last_attempt = None
    for key, copies in _unseen(inbox.inventory(), mailbox):
        if counts["processed"] >= BATCH_SIZE or monotonic() >= deadline:
            if last_attempt is None:
                # Listing an inbox can use the entire budget before a single download.
                raise MailboxPollFailed
            _resume_after(mailbox, last_attempt)
            break
        last_attempt = key
        try:
            parsed = _read(inbox, key, copies)
            if parsed is None:
                counts["ambiguous"] += 1
                continue
            receipt = _record(key, revision, *parsed)
        except _PolicyChanged:
            break
        except pop3.ItemError:
            counts["failed"] += 1
            continue
        except pop3.PollError:
            _resume_after(mailbox, key)
            raise
        except Exception:
            # One failed parse or rolled-back write must not block later messages.
            counts["failed"] += 1
            continue
        if receipt is not None:
            counts["processed"] += 1
            if receipt.outcome in (Receipt.Outcome.HELD, Receipt.Outcome.IGNORED):
                counts[receipt.outcome] += 1
            if receipt.reason == "oversized":
                counts["oversized"] += 1
    if counts["failed"] and not counts["processed"]:
        raise MailboxPollFailed
    return counts


def run(now=None):
    if policy.inbound_route() != "pop3":
        return {}
    mailbox = policy.active()
    if mailbox is None:
        return {}
    deadline = monotonic() + BUDGET_SECONDS
    with pop3.connect() as inbox:
        return _poll(inbox, mailbox.revision, deadline)
