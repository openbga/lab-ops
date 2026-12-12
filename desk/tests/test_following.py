"""Ticket followers and internal note mentions use ordinary staff access throughout."""

import pytest
from django.contrib.auth.models import Permission
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction

from clients.models import PortalAccess
from core.models import AuditEvent, UserPreference
from desk import following, notifications, services
from desk.follow_models import NoteMention, TicketFollow
from desk.models import EntryKind, ServiceRequest, Status
from desk.selectors import staff_requests
from jobs import outbox
from jobs.actor import system_account
from jobs.models import Notice
from region_access.models import RegionGrant, RegionPolicy
from routing.models import Event
from routing.services import create_rule
from teams.models import TeamPolicy

from .test_contract import new_request, seen
from .test_review_assignment_lock_order_verify3 import Held, Session

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def local_mail(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"


@pytest.fixture
def ticket(agent, category, clinic):
    return new_request(agent, category, client=clinic, subject="Private ticket subject")


@pytest.fixture
def colleague(make_user):
    return make_user("colleague", "technical")


def follow(actor, ticket, version=0, enabled=True):
    return following.set_following(
        actor=actor, ticket=ticket, expected_version=version, following=enabled
    )


def post(actor, ticket, kind=EntryKind.NOTE, **kwargs):
    return services.add_entry(
        actor=actor,
        request=ticket,
        expected_revision=seen(ticket),
        body="Private message @colleague",
        kind=kind,
        **kwargs,
    )


def test_personal_version_and_attributed_history(ticket, colleague, agent):
    assert following.follow_state(colleague, ticket) == (False, 0)
    choice = follow(colleague, ticket)
    assert following.follow_state(colleague, ticket) == (True, 1)
    assert following.follow_state(agent, ticket) == (False, 0)
    follow(colleague, ticket, 1, False)
    follow(colleague, ticket, 2)
    with pytest.raises(ValidationError, match="changed"):
        follow(colleague, ticket, 1, False)
    assert following.follow_state(colleague, ticket) == (True, 3)
    assert seen(ticket) == 1 and ticket.entries.count() == 2
    assert list(
        AuditEvent.objects.filter(actor=colleague, object_id=str(ticket.pk))
        .order_by("after__version")
        .values_list("action", "after__version")
    ) == [("request.followed", 1), ("request.unfollowed", 2), ("request.followed", 3)]
    with pytest.raises(DatabaseError), transaction.atomic():
        TicketFollow.objects.filter(pk=choice.pk).delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        TicketFollow.objects.filter(pk=choice.pk).update(following=False)
    assert not Notice.objects.exists()


def test_note_mentions_only_named_readers_once(ticket, agent, colleague, make_user):
    watcher = make_user("watcher", "technical")
    follow(watcher, ticket)
    post(agent, ticket)
    post(
        agent,
        ticket,
        EntryKind.CONTACT,
        contact={"direction": "to_client", "channel": "phone", "outcome": "spoke_with"},
    )
    assert not Notice.objects.exists()
    note = post(agent, ticket, mention_ids=[colleague.pk, colleague.pk])
    assert note.mentions.get().user == colleague
    assert not TicketFollow.objects.filter(user=colleague).exists()
    assert AuditEvent.objects.get(action="entry.mentioned", actor=agent).after == {
        "user_ids": [colleague.pk]
    }
    with pytest.raises(DatabaseError), transaction.atomic():
        NoteMention.objects.filter(entry=note).update(user=agent)
    row = Notice.objects.get()
    assert row.recipient == colleague and row.events == ["mentioned"]
    assert "Private" not in str(row.data)
    assert outbox.attempt(row.pk) == "sent"
    assert [m.to for m in mail.outbox] == [[colleague.email]]
    message = mail.outbox[0]
    assert notifications.PHRASES["mentioned"] in message.body
    assert ticket.number in message.body
    assert "Private" not in message.body + message.subject


def test_invalid_mentions_refuse_whole_change(ticket, agent, colleague, clinic_portal, make_user):
    inactive = make_user("inactive", "technical", is_active=False)
    machine = system_account()
    for invalid in [agent.pk, clinic_portal.pk, inactive.pk, machine.pk, 0, 2**63]:
        with pytest.raises(ValidationError) as exc:
            post(
                agent, ticket, mention_ids=[colleague.pk, invalid], new_status=Status.WAITING_CLIENT
            )
        assert "mentions" in exc.value.message_dict
    with pytest.raises(ValidationError, match="internal note"):
        post(agent, ticket, EntryKind.REPLY, mention_ids=[colleague.pk])
    PortalAccess.objects.create(user=clinic_portal, client=ticket.client, whole_organization=True)
    with pytest.raises(PermissionDenied):
        post(clinic_portal, ticket, EntryKind.REPLY, mention_ids=[colleague.pk])
    with pytest.raises(PermissionDenied):
        follow(clinic_portal, ticket)
    assert seen(ticket) == 1 and ticket.entries.count() == 2
    assert not NoteMention.objects.exists()
    assert not Notice.objects.exists()
    assert not AuditEvent.objects.filter(action="entry.mentioned").exists()


def test_live_recipient_picker_matches_ordinary_staff_scope(
    ticket, agent, colleague, make_user, join, clinic_portal
):
    admin = make_user("administrator", "admin")
    join(agent, ticket.team)
    picked = following.mention_recipients(agent, ticket)
    readers = [colleague, admin]

    def check():
        actual = set(picked.values_list("pk", flat=True))
        expected = {u.pk for u in readers if staff_requests(u).filter(pk=ticket.pk).exists()}
        assert actual == expected

    check()
    assert not following.mention_recipients(clinic_portal, ticket).exists()
    TeamPolicy.objects.create(is_enabled=True)
    check()
    colleague.user_permissions.add(Permission.objects.get(codename="access_all_teams"))
    check()
    ticket.category.is_restricted = True
    ticket.category.save()
    check()
    join(colleague, ticket.team)
    check()
    RegionPolicy.objects.create(is_enabled=True)
    check()
    RegionGrant.objects.create(user=admin, granted_by=admin)
    check()
    ticket.category.preset = "privacy"
    ticket.category.save()
    permission = Permission.objects.get(codename="view_patient_information")
    agent.user_permissions.add(permission)
    check()
    colleague.user_permissions.add(permission)
    check()
    agent.groups.clear()
    assert not picked.exists()
    with pytest.raises(ServiceRequest.DoesNotExist):
        following.follow_state(agent, ticket)
    with pytest.raises(PermissionDenied):
        follow(agent, ticket)


def test_delivery_suppressed_after_access_loss(ticket, agent, colleague, join):
    join(agent, ticket.team)
    membership = join(colleague, ticket.team)
    ticket.category.is_restricted = True
    ticket.category.save()
    follow(colleague, ticket)
    post(agent, ticket, EntryKind.REPLY)
    post(agent, ticket, mention_ids=[colleague.pk])
    rows = list(Notice.objects.all())
    assert len(rows) == 2
    membership.delete()
    for row in rows:
        assert outbox.attempt(row.pk) == "not_sent"
    assert mail.outbox == []
    with pytest.raises(ServiceRequest.DoesNotExist):
        follow(colleague, ticket, 1, False)
    with pytest.raises(ValidationError, match="colleagues"):
        post(agent, ticket, mention_ids=[colleague.pk])
    post(agent, ticket, EntryKind.REPLY)
    assert Notice.objects.count() == 2


@pytest.mark.parametrize("change", ["role", "inactive", "preference", "region", "team"])
def test_recheck_before_sending_follow_and_mention(ticket, agent, colleague, change):
    follow(colleague, ticket)
    post(agent, ticket, new_status=Status.WAITING_CLIENT, mention_ids=[colleague.pk])
    row = Notice.objects.get()
    assert set(row.events) == {"mentioned", "follow_status"}
    assert notifications.prepare_request_notice(row).event == "mentioned"
    if change == "role":
        colleague.groups.clear()
    elif change == "inactive":
        colleague.is_active = False
        colleague.save(update_fields=["is_active"])
    elif change == "preference":
        UserPreference.objects.create(user=colleague, key=notifications.OPT_OUT_KEY, value=False)
        post(agent, ticket, mention_ids=[colleague.pk])
        post(agent, ticket, EntryKind.REPLY)
        assert Notice.objects.count() == 1
    elif change == "region":
        RegionPolicy.objects.create(is_enabled=True)
    else:
        TeamPolicy.objects.create(is_enabled=True)
    assert outbox.attempt(row.pk) == "not_sent"
    assert mail.outbox == []


def test_unfollow_cancels_pending_mail_even_if_following_again(ticket, agent, colleague):
    follow(colleague, ticket)
    follow(agent, ticket)
    post(agent, ticket, EntryKind.REPLY, new_status=Status.WAITING_CLIENT)
    row = Notice.objects.get()
    assert row.recipient == colleague and set(row.events) == {"follow_status", "follow_reply"}
    assert notifications.prepare_request_notice(row).event == "follow_reply"
    follow(colleague, ticket, 1, False)
    follow(colleague, ticket, 2)
    assert outbox.attempt(row.pk) == "not_sent"
    post(agent, ticket, EntryKind.REPLY)
    assert outbox.attempt(Notice.objects.exclude(pk=row.pk).get().pk) == "sent"
    assert [m.to for m in mail.outbox] == [[colleague.email]]


def test_withdrawn_reply_no_longer_announced(ticket, agent, colleague, make_user):
    follow(colleague, ticket)
    entry = post(agent, ticket, EntryKind.REPLY)
    services.withdraw_reply(
        actor=make_user("supervisor", "supervisor"),
        entry=entry,
        reason="Correction",
        expected_revision=seen(ticket),
    )
    assert outbox.attempt(Notice.objects.get().pk) == "not_sent"


def test_assignee_and_follower_share_one_notice(ticket, agent, colleague, join, clinic_portal):
    join(colleague, ticket.team)
    follow(colleague, ticket)
    services.assign(
        actor=agent, request=ticket, team=ticket.team, assignee=colleague, expected_revision=1
    )
    assignment = Notice.objects.get()
    assert set(assignment.events) == {"assigned", "follow_assignment"}
    assert notifications.prepare_request_notice(assignment).event == "assigned"
    PortalAccess.objects.create(user=clinic_portal, client=ticket.client, whole_organization=True)
    post(clinic_portal, ticket, EntryKind.REPLY)
    reply = Notice.objects.exclude(pk=assignment.pk).get()
    assert set(reply.events) == {"client_reply", "follow_reply"}
    follow(colleague, ticket, 1, False)
    assert notifications.prepare_request_notice(reply).event == "client_reply"


def test_rules_choose_followers_from_final_assignment(
    ticket, agent, colleague, join, quality, make_user
):
    admin = make_user("administrator", "admin")
    join(agent, ticket.team)
    join(colleague, ticket.team)
    follow(colleague, ticket)
    follow(admin, ticket)
    follow(agent, ticket)
    create_rule(
        actor=admin,
        name="Route waiting work",
        event=Event.STATUS,
        conditions={"all": []},
        team=quality,
        reason="Test assignment",
    )
    TeamPolicy.objects.create(is_enabled=True)
    services.change_status(
        actor=agent, request=ticket, expected_revision=1, status=Status.WAITING_CLIENT
    )
    row = Notice.objects.get()
    assert row.recipient == admin and set(row.events) == {"follow_assignment", "follow_status"}


def test_rollback_discards_changes_audit_and_pending_notices(ticket, agent, colleague):
    with transaction.atomic():
        follow(colleague, ticket)
        post(agent, ticket, mention_ids=[colleague.pk], new_status=Status.WAITING_CLIENT)
        assert Notice.objects.exists()
        transaction.set_rollback(True)
    assert seen(ticket) == 1 and ticket.entries.count() == 2
    assert not TicketFollow.objects.exists()
    assert not NoteMention.objects.exists()
    assert not AuditEvent.objects.filter(
        action__in=["entry.mentioned", "request.followed"]
    ).exists()
    assert not Notice.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_competing_first_follows_are_serialized(ticket, colleague):
    first = Held(lambda: follow(colleague, ticket))
    second = Session(lambda: follow(colleague, ticket)).start()
    try:
        assert second.waiting_or_ended() == "waiting"
    finally:
        assert first.release() == "done"
        second.join()
    assert isinstance(second.error, ValidationError)
    assert following.follow_state(colleague, ticket) == (True, 1)
    assert AuditEvent.objects.filter(action="request.followed").count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_revocation_rejects_mention_and_note(ticket, agent, colleague):
    revoke = Held(colleague.groups.clear)
    try:
        with pytest.raises(ValidationError, match="access is changing"):
            post(agent, ticket, mention_ids=[colleague.pk])
    finally:
        assert revoke.release() == "done"
    assert seen(ticket) == 1 and not Notice.objects.exists()
    assert not NoteMention.objects.exists()
