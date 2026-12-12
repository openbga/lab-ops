"""Synthetic provider reports only. No transport or real addresses."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections

from accounts.models import User
from attachments.inspection import inspect_bytes
from clients.models import Client, ClientContact, ClientSite
from core.models import AuditEvent
from desk import mail, services
from desk.models import AuthorCapacity, EntryKind, ServiceRequest
from desk.selectors import staff_requests
from jobs.models import NoticeStatus
from region_access.models import RegionGrant, RegionPolicy
from routing import placement
from routing.engine import Busy
from routing.models import Event, Outcome, RuleRun
from routing.services import create_rule
from service_levels.models import ServiceTarget
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory
from teams.models import TeamMembership
from ticket_mail import intake, policy, review, threads
from ticket_mail.models import Delivery, HeldFile, HeldMessage, Mailbox, Receipt, Review
from ticket_mail.provider import ParsedMail
from ticket_mail.tests.test_provider import key_pair

pytestmark = pytest.mark.django_db

MESSAGE = ParsedMail(
    sender="liaison@clinic.example.invalid",
    recipient="desk@inbound.example.invalid",
    message_id="<first@clinic.example.invalid>",
    subject="Synthetic address question",
    body="Where is the new reception desk?",
    verified=True,
)
DIGEST = "f" * 64


@pytest.fixture
def reviewer(make_user):
    user = make_user("supervisor1", "supervisor")
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )
    return user


@pytest.fixture
def mailbox(settings, category, make_user):
    settings.TICKET_MAIL_ADDRESS = MESSAGE.recipient
    settings.SENDGRID_PARSE_PUBLIC_KEY = key_pair()[1]
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    return policy.save(
        actor=make_user("admin1", "admin"),
        enabled=True,
        category=category,
        text_categories=[],
        expected_revision=0,
        reason="Enable synthetic mailbox",
    )


@pytest.fixture
def contact(mailbox):
    return ClientContact.objects.create(
        client=Client.objects.create(name="Example Clinic"),
        name="Example Liaison",
        email=MESSAGE.sender.upper(),
    )


def _receive(**changes):
    return intake.receive(replace(MESSAGE, **changes), raw_digest=DIGEST)


def _release(reviewer, held):
    return review.decide(
        actor=reviewer, pk=held.pk, release=True, reason="Verified on a call to the recorded number"
    )


def test_new_mail_delivers_once_to_recorded_contact_and_site(contact, mailbox):
    site = ClientSite.objects.create(name="West", client=contact.client)
    contact.sites.add(site)
    result = _receive()
    assert result.outcome == "delivered"
    ticket = result.ticket
    assert ticket.contact == contact and ticket.site == site and ticket.category == mailbox.category
    assert ticket.entries.get(kind=EntryKind.REPLY).author_capacity == AuthorCapacity.CLIENT
    assert not Delivery.objects.exists()
    # Retries can be repackaged and re-signed, and must not overwrite the first decision.
    replay = replace(MESSAGE, sender=contact.email, body="Different message", verified=False)
    assert intake.receive(replay, raw_digest="a" * 64) == result
    assert Receipt.objects.count() == ServiceRequest.objects.count() == 1
    assert not HeldMessage.objects.exists()
    assert _receive(sender="other@example.invalid").reason == "unknown_contact"


@pytest.mark.parametrize("country", ["CA", "US"])
def test_reviewed_intake_routes_from_the_contact_site_before_starting_the_clock(
    regional_network, contact, reviewer, make_user, country
):
    # Both sites belong to North. Only the Canadian site matches the placement rule.
    n = regional_network
    contact.client.country = "NZ"
    contact.client.save()
    contact.sites.add(
        ClientSite.objects.create(name="Office", client=contact.client, country=country)
    )
    north = n.teams["NORTH"]
    place = placement.save(
        actor=n.admin,
        definition=placement.Definition(name="Canadian intake", country="CA", team=str(north.pk)),
        reason="Use the North desk for Canada.",
    )
    ordinary = create_rule(
        actor=n.admin,
        name="Triage other email",
        team=north,
        priority=Priority.HIGH,
        conditions={"all": [{"field": "channel", "op": "eq", "value": "email"}]},
        reason="Prioritize email that has no placement.",
    )
    target = ServiceTarget.objects.create(
        name="North response", laboratory=north.laboratory, first_response_minutes=25
    )
    member = make_user("north-member", "technical")
    TeamMembership.objects.create(user=member, team=north)
    reader = make_user("north-reader", "client_services")
    RegionGrant.objects.create(user=reader, granted_by=n.admin, region=n.regions["NORTH"])
    RegionGrant.objects.create(user=reviewer, granted_by=n.admin)
    RegionPolicy.objects.create(is_enabled=True)

    receipt = _receive(verified=False)
    assert not RuleRun.objects.exists() and not ServiceRequest.objects.exists()
    ticket = _release(reviewer, receipt.heldmessage).ticket
    ticket.refresh_from_db()
    assert (ticket.country, ticket.region) == (country, n.regions["NORTH"])
    assert ticket.team == north and ticket.laboratory == north.laboratory
    assert ticket.clock.target == target
    assert staff_requests(member).get() == staff_requests(reader).get() == ticket
    # The administrator is a member of the original laboratory only.
    assert not staff_requests(n.admin).exists()
    runs = ticket.rule_runs.order_by("pk").values_list("rule_id", "outcome")
    if country == "CA":
        assert list(runs) == [(place.pk, Outcome.APPLIED)]
        assert ticket.priority == Priority.NORMAL
    else:
        assert list(runs) == [(place.pk, Outcome.UNMATCHED), (ordinary.pk, Outcome.APPLIED)]
        assert ticket.priority == Priority.HIGH
    assert _receive(verified=False) == receipt
    assert ServiceRequest.objects.count() == 1


@pytest.mark.parametrize("active", [True, False])
def test_shared_address_never_selects_an_organization(contact, active):
    ClientContact.objects.create(
        client=Client.objects.create(name="Other Clinic"),
        name="Another Liaison",
        email=MESSAGE.sender,
        is_active=active,
    )
    assert _receive().reason == "unknown_contact"
    assert not HeldMessage.objects.get().can_release


def test_site_is_not_guessed_or_widened(contact):
    a = ClientSite.objects.create(name="A", client=contact.client)
    b = ClientSite.objects.create(name="B", client=contact.client, is_active=False)
    contact.sites.add(a, b)
    assert _receive().reason == "unavailable_site"
    contact.sites.remove(a)
    assert _receive(message_id="<b@example.invalid>").reason == "unavailable_site"
    assert not ServiceRequest.objects.exists()


def test_invalid_or_automatic_reports_cannot_release_or_retain_files(contact, reviewer):
    assert _receive(issue="automatic").outcome == "ignored"
    assert not HeldMessage.objects.exists()
    malformed = ParsedMail(issue="invalid_headers")
    first = intake.receive(malformed, raw_digest=DIGEST)
    assert first == intake.receive(malformed, raw_digest=DIGEST)
    assert first != intake.receive(malformed, raw_digest="b" * 64)
    file = inspect_bytes("list.txt", b"synthetic")
    issue = _receive(message_id="<bad@example.invalid>", issue="invalid_attachment", files=(file,))
    held = issue.heldmessage
    assert not held.body and not HeldFile.objects.exists()
    with pytest.raises(ValidationError):
        _release(reviewer, held)
    assert not Review.objects.exists()
    assert not ServiceRequest.objects.exists()


@pytest.mark.parametrize(
    "changes, expected",
    [
        ({"subject": "  "}, "invalid_subject"),
        ({"subject": "x" * 121}, "invalid_subject"),
        ({"body": " "}, "invalid_body"),
        ({"recipient": "desk@elsewhere.example.invalid"}, "invalid_thread"),
        ({"in_reply_to": ("<unknown@example.invalid>",)}, "invalid_thread"),
    ],
)
def test_unmatched_or_invalid_mail_never_opens_a_ticket(contact, changes, expected):
    result = _receive(**changes)
    assert result.reason == expected and not result.heldmessage.can_release
    assert not ServiceRequest.objects.exists()


def test_independent_review_keeps_message_and_files_out_of_audit(contact, reviewer):
    file = inspect_bytes("example.txt", b"synthetic attachment")
    receipt = _receive(verified=False, files=(file,))
    assert receipt.reason == "unverified_sender" and not ServiceRequest.objects.exists()
    item = review.pending(reviewer).get()
    assert {"sender", "subject", "body"} <= item.get_deferred_fields()
    message = review.read(actor=reviewer, pk=item.pk)
    assert message.body == MESSAGE.body and message.can_release
    assert AuditEvent.objects.filter(action="ticket_mail.read", actor=reviewer).exists()
    with pytest.raises(ValidationError):
        review.decide(actor=reviewer, pk=item.pk, release=True, reason=" ")
    decision = _release(reviewer, message)
    assert decision.reviewer == reviewer and decision.reason
    assert bytes(decision.ticket.attachments.get().blob.data) == file.data
    assert not review.pending(reviewer).exists()
    with pytest.raises(HeldMessage.DoesNotExist):
        review.read(actor=reviewer, pk=item.pk)
    with pytest.raises(ValidationError, match="already been reviewed"):
        _release(reviewer, message)
    assert _receive() == receipt
    assert ServiceRequest.objects.count() == 1
    audit = str(list(AuditEvent.objects.filter(action__startswith="ticket_mail.").values()))
    for private in [MESSAGE.body, MESSAGE.subject, MESSAGE.sender, decision.reason, file.name]:
        assert private not in audit


@pytest.mark.parametrize("change", ["address", "revision", "site", "category"])
def test_a_release_cannot_follow_a_changed_destination(contact, reviewer, mailbox, change):
    held = _receive(verified=False).heldmessage
    if change == "address":
        ClientContact.objects.filter(pk=contact.pk).update(email="other@example.invalid")
        ClientContact.objects.create(
            client=Client.objects.create(name="Other"), name="Another", email=MESSAGE.sender
        )
    elif change == "revision":
        ClientContact.objects.filter(pk=contact.pk).update(revision=contact.revision + 1)
    elif change == "site":
        contact.sites.add(ClientSite.objects.create(name="New", client=contact.client))
    else:
        other = RequestCategory.objects.create(
            name="Other", key="other", parent=mailbox.category.parent, client_may_raise=True
        )
        Mailbox.objects.update(category=other)
    with pytest.raises(ValidationError, match="cannot be released"):
        _release(reviewer, held)
    assert not Review.objects.exists() and not ServiceRequest.objects.exists()
    dismissed = review.decide(
        actor=reviewer, pk=held.pk, release=False, reason="Destination changed"
    )
    assert dismissed.ticket is None and not review.pending(reviewer).exists()


@pytest.mark.parametrize("change", ["role", "capability", "scope", "inactive", "off"])
def test_every_review_operation_rechecks_current_access(contact, reviewer, change):
    held = _receive(verified=False).heldmessage
    assert review.pending(reviewer).exists()
    if change == "role":
        reviewer.groups.clear()
    elif change == "capability":
        reviewer.user_permissions.clear()
    elif change == "scope":
        RegionPolicy.objects.update_or_create(pk=1, defaults={"is_enabled": True})
    elif change == "inactive":
        User.objects.filter(pk=reviewer.pk).update(is_active=False)
    else:
        Mailbox.objects.update(enabled=False)
        assert _receive() is None
    with pytest.raises(PermissionDenied):
        review.pending(reviewer)
    with pytest.raises(PermissionDenied):
        review.read(actor=reviewer, pk=held.pk)
    with pytest.raises(PermissionDenied):
        _release(reviewer, held)
    assert not Review.objects.exists()
    assert not AuditEvent.objects.filter(action="ticket_mail.read").exists()


def test_failed_write_rolls_back_before_hold_and_contention_can_retry(contact, monkeypatch):
    real_deliver = mail.deliver

    def busy(**kwargs):
        real_deliver(**kwargs)
        raise Busy("Try again")

    def refused(**kwargs):
        real_deliver(**kwargs)
        raise ValidationError("A sensitive file name")

    monkeypatch.setattr(mail, "deliver", busy)
    with pytest.raises(Busy):
        _receive()
    assert not Receipt.objects.exists() and not ServiceRequest.objects.exists()
    monkeypatch.setattr(mail, "deliver", refused)
    assert _receive().reason == "delivery_refused"
    assert not ServiceRequest.objects.exists() and not Review.objects.exists()


@pytest.fixture
def delivery(contact, reviewer, django_capture_on_commit_callbacks):
    ticket = _receive(message_id="<start@example.invalid>").ticket
    with django_capture_on_commit_callbacks(execute=True):
        entry = services.add_entry(
            request=ticket,
            actor=reviewer,
            kind=EntryKind.REPLY,
            expected_revision=ticket.revision,
            body="Staff reply",
        )
    return Delivery.objects.get(entry=entry, notice__status=NoticeStatus.SENT)


def test_signed_reply_and_manual_release_append_only_to_same_ticket(delivery, reviewer, make_user):
    ticket = delivery.entry.request
    rule = create_rule(
        actor=make_user("rule-admin", "admin"),
        name="Check client replies",
        event=Event.CLIENT_REPLY,
        conditions={"all": []},
        note="Check the pickup time.",
        reason="Flag each new reply for the desk.",
    )
    runs = ticket.rule_runs.filter(rule=rule, outcome=Outcome.APPLIED)
    assert _receive(recipient=threads.reply_address(delivery)).ticket == ticket
    assert runs.count() == 1
    held = _receive(
        verified=False, in_reply_to=(delivery.message_id,), message_id="<another@example.invalid>"
    ).heldmessage
    assert held.thread_reference == delivery.reference
    assert runs.count() == 1
    assert _release(reviewer, held).ticket == ticket
    assert runs.count() == 2
    assert ticket.entries.filter(kind=EntryKind.NOTE, body="Check the pickup time.").count() == 2
    assert ServiceRequest.objects.count() == 1
    assert (
        ticket.entries.filter(author_capacity=AuthorCapacity.CLIENT, body=MESSAGE.body).count() == 3
    )


@pytest.mark.parametrize("change", ["revision", "withdraw", "site", "category"])
def test_changed_thread_blocks_signed_address_and_pending_release(delivery, reviewer, change):
    address = threads.reply_address(delivery)
    held = _receive(verified=False, recipient=address).heldmessage
    ticket = delivery.entry.request
    if change == "revision":
        ClientContact.objects.filter(pk=delivery.contact_id).update(
            revision=delivery.contact_revision + 1
        )
    elif change == "withdraw":
        services.withdraw_reply(
            actor=reviewer,
            entry=delivery.entry,
            reason="Sent in error",
            expected_revision=ticket.revision,
        )
    elif change == "site":
        site = ClientSite.objects.create(name="New", client=ticket.client)
        ServiceRequest.objects.filter(pk=ticket.pk).update(site=site)
    else:
        RequestCategory.objects.filter(pk=ticket.category_id).update(is_restricted=True)
    with pytest.raises(ValidationError):
        _release(reviewer, held)
    result = _receive(recipient=address, message_id="<later@example.invalid>")
    assert result.reason == "invalid_thread" and not result.heldmessage.can_release
    assert ServiceRequest.objects.count() == 1


def _race(operation):
    gate = Barrier(2, timeout=10)

    def run():
        try:
            gate.wait()
            return operation()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run) for _ in range(2)]
        return [future.result(timeout=30) for future in futures]


@pytest.mark.django_db(transaction=True)
def test_concurrent_retries_and_decisions_commit_once(contact, reviewer):
    first, second = _race(lambda: _receive(verified=False))
    assert first == second and HeldMessage.objects.count() == 1
    held = first.heldmessage

    def attempt_release():
        try:
            return _release(reviewer, held)
        except ValidationError as error:
            assert "already been reviewed" in str(error)
            return None

    assert sum(bool(result) for result in _race(attempt_release)) == 1
    assert ServiceRequest.objects.count() == Review.objects.count() == 1
