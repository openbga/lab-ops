"""Desk writes for a verified contact, independent of portal access. Synthetic mail only."""

from dataclasses import replace

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from attachments.inspection import inspect_bytes
from attachments.services import file_bytes, readable_attachment
from clients.models import ClientContact, PortalAccess
from core.models import AuditEvent
from desk import mail, services
from desk.models import AuthorCapacity, Channel, EntryKind, ServiceRequest, Status
from desk.tests.test_contract import new_request, set_status
from desk.visibility import client_visible
from jobs.models import Notice
from request_forms.models import RequestTemplate
from routing import placement
from routing.models import Event, RuleRun
from routing.services import create_rule
from service_levels.models import ServiceTarget
from taxonomy.models import RequestCategory
from ticket_mail import policy
from ticket_mail.models import Delivery, Mailbox

pytestmark = pytest.mark.django_db


@pytest.fixture
def message(category, clinic_contact, make_user, monkeypatch):
    monkeypatch.setattr(policy, "available", lambda: True)
    box = policy.save(
        actor=make_user("mail_admin", "admin"),
        enabled=True,
        category=category,
        text_categories=[],
        expected_revision=0,
        reason="Enable synthetic mail.",
    )
    return dict(
        actor=box.actor,
        category=category,
        contact=clinic_contact,
        site=None,
        subject="Sample schedule",
        body="Please confirm our pickup.",
        ticket_id=None,
        files=(inspect_bytes("pickup.txt", b"Test pickup"),),
    )


def test_new_email_uses_current_placement_and_clock(
    message, category, clinic_contact, clinic_site, clinic_portal, regional_network
):
    network = regional_network
    clinic_contact.sites.add(clinic_site)
    clinic_site.country = "CA"
    clinic_site.save()
    RequestCategory.objects.filter(pk=category.pk).update(
        is_complaint=True, default_priority="high"
    )
    placement.save(
        actor=network.admin,
        reason="Route Canadian questions.",
        definition=placement.Definition(
            name="Canadian questions", country="CA", team=str(network.teams["NORTH"].pk)
        ),
    )
    target = ServiceTarget.objects.create(
        name="North", laboratory=network.laboratories["NORTH"], first_response_minutes=45
    )
    message["site"] = clinic_site
    ticket = mail.deliver(**message)
    assert ticket.channel == Channel.EMAIL and ticket.created_by == message["actor"]
    assert ticket.client == clinic_contact.client and ticket.contact == clinic_contact
    assert ticket.site == clinic_site and ticket.country == "CA"
    assert ticket.region == network.regions["NORTH"] and ticket.team == network.teams["NORTH"]
    assert ticket.laboratory == network.laboratories["NORTH"]
    assert ticket.priority == "high" and ticket.is_complaint
    assert ticket.clock.target == target and ticket.clock.first_response_met_at is None
    entry = client_visible(ticket.entries).get()
    assert entry.author == message["actor"] and entry.author_capacity == AuthorCapacity.CLIENT
    assert entry.body == message["body"]
    assert not Delivery.objects.exists()
    attachment = entry.attachments.get()
    assert file_bytes(attachment) == b"Test pickup"
    with pytest.raises(attachment.DoesNotExist):
        readable_attachment(clinic_portal, attachment.pk)
    grant = PortalAccess.objects.create(user=clinic_portal, client=ticket.client)
    grant.sites.add(clinic_site)
    assert readable_attachment(clinic_portal, attachment.pk) == attachment
    events = AuditEvent.objects.filter(actor=message["actor"])
    assert {"request.created", "entry.added", "attachment.added"} <= set(
        events.values_list("action", flat=True)
    )
    payload = str(list(events.values_list("after", flat=True)))
    for text in (
        message["subject"],
        message["body"],
        clinic_contact.email,
        attachment.original_name,
    ):
        assert text not in payload


def _assigned_ticket(message, agent, join, status):
    ServiceTarget.objects.create(name="Any", resolution_minutes=60)
    ticket = mail.deliver(**message)
    join(agent, ticket.team)
    ticket = services.assign(
        actor=agent,
        request=ticket,
        expected_revision=ticket.revision,
        team=ticket.team,
        assignee=agent,
    )
    return services.change_status(
        actor=agent,
        request=ticket,
        expected_revision=ticket.revision,
        status=status,
        summary="Pickup confirmed." if status == Status.RESOLVED else "",
    )


@pytest.mark.parametrize("status", [Status.WAITING_CLIENT, Status.RESOLVED])
def test_client_reply_reopens_and_notifies_assignee(message, agent, join, make_user, status):
    ticket = _assigned_ticket(message, agent, join, status)
    create_rule(
        actor=make_user("rules", "admin"),
        name="Prioritize client replies",
        event=Event.CLIENT_REPLY,
        conditions={"all": []},
        priority="high",
        reason="Follow up quickly.",
    )
    message.update(ticket_id=ticket.pk, category=None, body="New question", subject="Re: schedule")
    updated = mail.deliver(**message)
    assert updated.status == Status.OPEN and updated.resolved_at is None
    assert updated.revision == ticket.revision + 1 and updated.subject == ticket.subject
    assert updated.clock.paused_since is None and updated.clock.resolution_met_at is None
    assert updated.priority == "high"
    assert RuleRun.objects.filter(request=ticket, event=Event.CLIENT_REPLY).exists()
    entry = client_visible(updated.entries).get(body="New question")
    assert entry.author_capacity == AuthorCapacity.CLIENT
    assert entry.attachments.get().uploaded_by == message["actor"]
    assert Notice.objects.get(recipient=agent, events=["client_reply"]).data["entries"] == {
        "client_reply": [entry.pk]
    }
    assert not Delivery.objects.exists()


@pytest.mark.parametrize("reply", [False, True])
def test_failed_reinspection_rolls_back_every_write(message, agent, join, reply):
    if reply:
        ticket = _assigned_ticket(message, agent, join, Status.WAITING_CLIENT)
        revision = ticket.revision
        paused = ticket.clock.paused_since
        assert paused is not None
        message.update(ticket_id=ticket.pk, category=None)
    before = AuditEvent.objects.count()
    message["files"] = (replace(message["files"][0], data=b"<html>changed</html>"),)
    with pytest.raises(ValidationError):
        mail.deliver(**message)
    assert AuditEvent.objects.count() == before
    if reply:
        ticket.refresh_from_db()
        assert ticket.status == Status.WAITING_CLIENT and ticket.revision == revision
        assert ticket.clock.paused_since == paused
        assert client_visible(ticket.entries).count() == 1
        assert not Notice.objects.filter(recipient=agent, events=["client_reply"]).exists()
    else:
        assert not ServiceRequest.objects.exists()


def test_machine_is_confined_to_the_enabled_mailbox(message, agent, category, sample_category):
    with pytest.raises(PermissionDenied):
        new_request(message["actor"], category)
    ticket = mail.deliver(**message)
    with pytest.raises(PermissionDenied):
        services.add_entry(
            actor=message["actor"],
            request=ticket,
            kind=EntryKind.REPLY,
            body="Test",
            expected_revision=ticket.revision,
        )
    for change in ({"actor": agent}, {"category": sample_category}):
        with pytest.raises(PermissionDenied):
            mail.deliver(**(message | change))
    Mailbox.objects.update(enabled=False)
    with pytest.raises(PermissionDenied):
        mail.deliver(**message)
    assert ServiceRequest.objects.count() == 1


@pytest.mark.parametrize("change", ["restricted", "privacy", "retired_group", "revision", "site"])
def test_recheck_after_the_contact_and_thread_were_matched(
    message, category, clinic_site, clinic_contact, change
):
    ticket = mail.deliver(**message)
    if change == "restricted":
        RequestCategory.objects.filter(pk=category.pk).update(is_restricted=True)
    elif change == "privacy":
        RequestCategory.objects.filter(pk=category.pk).update(preset="privacy")
    elif change == "retired_group":
        RequestCategory.objects.filter(pk=category.parent_id).update(is_active=False)
    elif change == "revision":
        ClientContact.objects.filter(pk=clinic_contact.pk).update(revision=2)
    else:
        clinic_contact.sites.add(clinic_site)
    for ticket_id in (None, ticket.pk):
        with pytest.raises(PermissionDenied):
            mail.deliver(**(message | {"ticket_id": ticket_id}))
    assert ServiceRequest.objects.count() == 1 and ticket.entries.count() == 2


def test_no_new_intake_when_a_form_is_added_and_no_reply_to_closed_ticket(message, category):
    ticket = set_status(mail.deliver(**message), Status.CLOSED)
    RequestTemplate.objects.create(name="Pickup", key="pickup", category=category)
    with pytest.raises(PermissionDenied):
        mail.deliver(**message)
    with pytest.raises(ValidationError, match="closed"):
        mail.deliver(**(message | {"ticket_id": ticket.pk}))
    assert ServiceRequest.objects.count() == 1 and ticket.entries.count() == 2
