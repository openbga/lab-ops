"""Ticket rules tell only eligible staff. All accounts and messages are synthetic."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.urls import reverse

from accounts.models import User
from audit_review import access_report
from clients.models import Client
from core.models import AuditEvent, UserPreference
from desk.models import ServiceRequest
from desk.notifications import OPT_OUT_KEY, staff_recipient, staff_recipients
from jobs import actor as jobs_actor
from jobs import outbox
from jobs.models import JobSettings, Notice, NotSentReason
from routing import actor, notices
from routing.services import create_rule
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def local_mail(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.PUBLIC_URL = "https://example.invalid"


@pytest.fixture
def ticket(staff, client_org):
    agent = staff("agent", "technical")
    client_org.account_owner = agent
    client_org.save()
    team = Team.objects.create(name="Returns", slug="returns")
    TeamMembership.objects.create(user=agent, team=team, is_lead=True)
    group = RequestCategory.objects.create(name="Supplies", key="supplies")
    category = RequestCategory.objects.create(name="Boxes", key="boxes", parent=group)
    return ServiceRequest.objects.create(
        number="REQ-000001",
        category=category,
        channel="phone",
        subject="Private subject",
        team=team,
        client=client_org,
        assignee=agent,
        created_by=staff("editor", "admin"),
    )


def revision(ticket, *choices):
    return create_rule(
        actor=ticket.created_by,
        event="priority",
        name="Private rule",
        note="Private note",
        conditions={"all": []},
        reason="Private rationale",
        notify=list(choices),
    ).current


def tell(ticket, rule):
    return notices.tell(request=ticket, revision=rule, actor=actor.system_account())


def test_own_identity_even_if_a_person_has_the_same_name(staff):
    person = staff(actor.USERNAME, "technical")
    scheduled = jobs_actor.system_account()
    rules = actor.system_account()
    assert actor.system_account() == rules
    assert rules.get_full_name() == "Automation rules"
    assert rules.username.startswith("automation-rules-") and rules.email.endswith(".invalid")
    assert not (
        rules.is_active or rules.has_usable_password() or rules.is_staff or rules.is_superuser
    )
    assert not (rules.client_id or rules.groups.exists() or rules.user_permissions.exists())
    assert jobs_actor.system_account_ids() == {scheduled.pk, rules.pk}
    assert not actor.is_rule_account(person) and not actor.is_rule_account(scheduled)
    assert JobSettings.objects.get().rule_account == rules
    assert jobs_actor.system_account() == scheduled
    event = AuditEvent.objects.get(action="routing.system_account_created")
    assert event.actor == rules and event.object_id == str(rules.pk)
    assert not access_report.accounts({"kind": "staff"}).filter(pk=rules.pk).exists()
    row = access_report.describe([rules])[0]
    assert row.kind == "Automation rules" and row.status == "Nobody signs in"


def test_never_signs_in_or_receives_work_if_activated(client, ticket):
    rules = actor.system_account()
    password = "Synthetic-test-passphrase-42"
    rules.is_active = True
    rules.set_password(password)
    rules.save()
    rules.groups.add(*ticket.assignee.groups.all())
    TeamMembership.objects.create(team=ticket.team, user=rules)
    response = client.post(
        reverse("account_login"), {"login": rules.username, "password": password}
    )
    assert response["Location"] == reverse("account_inactive")
    assert "_auth_user_id" not in client.session
    assert tell(ticket, revision(ticket, "members")) == 1
    assert Notice.objects.get().recipient == ticket.assignee


def test_tell_only_as_rules_in_the_change_that_caused_it(ticket):
    rule = revision(ticket, "members")
    with pytest.raises(PermissionDenied):
        notices.tell(request=ticket, revision=rule, actor=jobs_actor.system_account())
    with transaction.atomic():
        assert tell(ticket, rule) == 1
        transaction.set_rollback(True)
    assert not Notice.objects.exists() and not mail.outbox
    assert actor.system_account_id() is None


def test_one_number_only_notice_per_person_after_commit(
    ticket, staff, django_capture_on_commit_callbacks
):
    member = staff("member", "client_services")
    named = staff("named", "supervisor")
    TeamMembership.objects.create(team=ticket.team, user=member)
    rule = revision(
        ticket, "assignee", "leads", "members", "owner", f"staff:{named.pk}", f"staff:{member.pk}"
    )
    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            assert tell(ticket, rule) == 3
            assert not mail.outbox
            assert (
                Notice.objects.filter(
                    topic=notices.TOPIC, data={"revision": rule.pk}, events=[notices.EVENT]
                ).count()
                == 3
            )
    assert len(mail.outbox) == 3
    assert {m.to[0] for m in mail.outbox} == {member.email, named.email, ticket.assignee.email}
    for message in mail.outbox:
        text = message.subject + message.body
        assert ticket.number in text and "Private" not in text and ticket.client.name not in text
        assert "https://example.invalid" in message.body


@pytest.mark.parametrize("choice", ["assignee", "owner", "leads", "members", "named"])
def test_recipient_selection_is_rechecked_even_if_ticket_stays_readable(ticket, choice):
    selected = f"staff:{ticket.assignee_id}" if choice == "named" else choice
    assert tell(ticket, revision(ticket, selected)) == 1
    notice = Notice.objects.get()
    if choice == "assignee":
        ServiceRequest.objects.filter(pk=ticket.pk).update(assignee=None)
    elif choice == "owner":
        Client.objects.filter(pk=ticket.client_id).update(account_owner=None)
    elif choice == "leads":
        TeamMembership.objects.filter(team=ticket.team).update(is_lead=False)
    elif choice == "members":
        TeamMembership.objects.filter(team=ticket.team).delete()
    else:
        ticket.assignee.groups.clear()
    assert outbox.attempt(notice.pk) == "not_sent"
    notice.refresh_from_db()
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
    assert not mail.outbox


@pytest.mark.parametrize("change", ["deactivate", "preference", "restricted", "address"])
def test_scope_account_and_preference_at_both_recording_and_sending(ticket, staff, change):
    named = staff("named", "technical")
    rule = revision(ticket, f"staff:{named.pk}")
    assert tell(ticket, rule) == 1
    notice = Notice.objects.get()
    account = User.objects.filter(pk=named.pk)
    if change == "deactivate":
        account.update(is_active=False)
    elif change == "preference":
        UserPreference.objects.create(user=named, key=OPT_OUT_KEY, value=False)
    elif change == "restricted":
        RequestCategory.objects.filter(pk=ticket.category_id).update(is_restricted=True)
    else:
        account.update(email="")
    assert tell(ticket, rule) == 0
    assert outbox.attempt(notice.pk) == "not_sent"
    assert not mail.outbox


def test_staff_recipients_match_individual_checks_as_scope_changes(
    ticket, staff, portal_user, django_assert_num_queries
):
    from accounts.tests.test_grant_ends import capability
    from region_access.models import RegionGrant, RegionPolicy
    from teams.models import TeamPolicy

    supervisor = staff("reviewer", "supervisor")
    outsider = staff("outside", "technical")
    muted = staff("muted", "supervisor")
    UserPreference.objects.create(user=muted, key=OPT_OUT_KEY, value=False)
    people = [
        ticket.assignee,
        ticket.created_by,
        supervisor,
        outsider,
        muted,
        portal_user(ticket.client),
        actor.system_account(),
    ]

    def check():
        eligible = {user for user in people if staff_recipient(user, ticket)}
        with django_assert_num_queries(1):
            assert set(staff_recipients(ticket)) == eligible
        return eligible

    assert outsider in check()
    TeamPolicy.objects.create(is_enabled=True)
    assert outsider not in check()
    RegionPolicy.objects.create(is_enabled=True)
    assert supervisor not in check()
    RegionGrant.objects.create(user=supervisor, granted_by=ticket.created_by)
    assert supervisor in check()
    RequestCategory.objects.filter(pk=ticket.category_id).update(
        is_restricted=True, preset="privacy"
    )
    assert supervisor not in check()
    supervisor.user_permissions.add(capability("view_patient_information"))
    assert check() == {supervisor}


def test_missing_owner_does_not_select_an_unrelated_staff_account(ticket):
    ServiceRequest.objects.filter(pk=ticket.pk).update(client=None)
    ticket.refresh_from_db()
    assert tell(ticket, revision(ticket, "owner")) == 0
    assert not Notice.objects.exists()


def test_portal_accounts_are_not_staff_even_when_named_as_owner(ticket, portal_user):
    portal = portal_user(ticket.client)
    with pytest.raises(ValidationError):
        revision(ticket, f"staff:{portal.pk}")
    Client.objects.filter(pk=ticket.client_id).update(account_owner=portal)
    assert tell(ticket, revision(ticket, "owner")) == 0
    assert not Notice.objects.exists()


def test_named_member_still_selected_after_handing_over_assignment(ticket):
    rule = revision(ticket, "assignee", f"staff:{ticket.assignee_id}")
    assert tell(ticket, rule) == 1
    notice = Notice.objects.get()
    ServiceRequest.objects.filter(pk=ticket.pk).update(assignee=None)
    User.objects.filter(pk=ticket.assignee_id).update(email="changed@example.invalid")
    assert outbox.attempt(notice.pk) == "sent"
    assert mail.outbox[0].to == ["changed@example.invalid"]


@pytest.mark.django_db(transaction=True)
def test_concurrent_owner_change_defers_delivery_until_the_new_owner_is_known(ticket, monkeypatch):
    monkeypatch.setattr(outbox, "send_after_commit", lambda ids: None)
    rule = revision(ticket, "owner")
    with transaction.atomic():
        assert tell(ticket, rule) == 1
    notice = Notice.objects.get()

    def attempt():
        try:
            return outbox.attempt(notice.pk)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as worker, transaction.atomic():
        Client.objects.filter(pk=ticket.client_id).update(account_owner=None)
        assert worker.submit(attempt).result(timeout=10) == "busy"
    notice.refresh_from_db()
    assert notice.attempts == 0
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "not_sent"
    assert not mail.outbox


def test_team_access_applies_to_rule_delivery_and_job_totals(ticket, staff):
    from accounts.roles import ALL_TEAMS_CAPABILITY
    from accounts.tests.test_grant_ends import capability
    from jobs.selectors import notice_counts, notices_needing_attention
    from teams.models import TeamPolicy

    named = staff("named", "technical")
    rule = revision(ticket, f"staff:{named.pk}")
    TeamPolicy.objects.create(is_enabled=True)
    assert tell(ticket, rule) == 0
    grant = capability(ALL_TEAMS_CAPABILITY)
    named.user_permissions.add(grant)
    assert tell(ticket, rule) == 1
    notice = Notice.objects.get()
    Notice.objects.filter(pk=notice.pk).update(attempts=1)
    assert notice_counts(named)["attention"] == 1
    assert notices_needing_attention(named)[0].ticket_id == ticket.pk
    named.user_permissions.remove(grant)
    assert notice_counts(named)["attention"] == 0
    assert notices_needing_attention(named) == []
    assert notice_counts(ticket.created_by)["attention"] == 1
    assert outbox.attempt(notice.pk) == "not_sent"
    assert not mail.outbox
