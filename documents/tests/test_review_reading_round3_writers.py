"""Ordering of a team join with other transactions that use the same rows."""

from datetime import timedelta
from functools import partial
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts import deactivation
from core.models import AuditEvent
from desk.tests.conftest import category as category
from desk.tests.conftest import group as group
from desk.tests.test_contract import new_request
from documents import reading, services
from documents.models import ReadingAssignment, ReadingRequest
from internal_audits import services as auditing
from internal_audits.tests.conftest import go, prepare_and_sign
from internal_audits.tests.conftest import make_audit as make_audit
from internal_audits.tests.conftest import manager as manager
from internal_audits.tests.conftest import modules_on as modules_on
from internal_audits.tests.conftest import plan_args as plan_args
from internal_audits.tests.conftest import sup as sup
from jobs import outbox
from jobs.actor import system_account
from jobs.models import Notice, NoticeStatus
from service_levels.jobs import notice_breaches
from service_levels.models import RequestClock
from teams import services as teams
from teams.models import TeamMembership

from .test_flow import fresh, new_document
from .test_reading_requests import assign, release
from .test_review_reading_round2_writers import overlapping

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def assigned_document(module_on, lead, team, director, pdf):
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    assign(lead, document, team=team)
    return document, version


def test_join_and_assignment_with_two_targets_return_their_normal_results(
    module_on, lead, admin, team, tech, director, pdf
):
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    assign(lead, document, team=team)

    def invalid_choice():
        with pytest.raises(ValidationError, match=reading.ASSIGN_ONE):
            assign(lead, document, team=team, person=tech)

    read_member = teams._staff_member
    with overlapping(invalid_choice) as submit_choice:

        def member_read(person):
            member = read_member(person)
            submit_choice()
            return member

        with patch.object(teams, "_staff_member", member_read):
            teams.add_member(actor=admin, user=tech, team=team)
    assert TeamMembership.objects.filter(team=team, user=tech).exists()
    assert ReadingRequest.objects.filter(version=version, person=tech).count() == 1
    assert not ReadingAssignment.objects.filter(document=document, person=tech).exists()


@pytest.mark.parametrize("explicit_team", [True, False], ids=["selected-team", "category-team"])
def test_intake_sees_the_new_member_after_the_join_commits(
    assigned_document, team, tech, lead, admin, category, explicit_team
):
    _, version = assigned_document
    category.default_team = team
    category.save(update_fields=["default_team"])
    intake = partial(
        new_request, admin, category, assignee=tech, team=team if explicit_team else None
    )
    with overlapping(intake) as start_intake:
        with transaction.atomic():
            teams.add_member(actor=lead, team=team, user=tech)
            created = start_intake()
            assert not created.done(), "Intake should wait for the member's account."
    ticket = created.result()
    assert (ticket.team_id, ticket.assignee_id) == (team.pk, tech.pk)
    assert ReadingRequest.objects.filter(version=version, person=tech).count() == 1


def test_team_rename_finishes_before_a_join_waiting_on_the_team(
    assigned_document, team, lead, admin, tech
):
    _, version = assigned_document
    with overlapping(partial(teams.add_member, actor=lead, team=team, user=tech)) as start:
        with transaction.atomic():
            teams.update_team(
                actor=admin,
                team_id=team.pk,
                expected_revision=team.revision,
                name="Renamed chemistry",
                reason="Bench renamed.",
            )
            joined = start()
            assert not joined.done()
    assert fresh(team).name == "Renamed chemistry" and joined.result().user_id == tech.pk
    assert ReadingRequest.objects.filter(version=version, person=tech).exists()


@pytest.mark.parametrize("change", ["lead", "remove"])
def test_membership_change_to_the_supervisor_waits_for_their_join(
    assigned_document, team, lead, admin, tech, change
):
    _, version = assigned_document
    own = teams.add_member(actor=admin, team=team, user=lead)
    operation = (
        partial(teams.set_lead, actor=admin, membership=own, is_lead=True)
        if change == "lead"
        else partial(teams.remove_member, actor=admin, membership=own)
    )
    with overlapping(operation) as start_change:
        with transaction.atomic():
            teams.add_member(actor=lead, team=team, user=tech)
            changed = start_change()
            assert not changed.done()
    assert TeamMembership.objects.filter(user=lead, team=team, is_lead=True).exists() == (
        change == "lead"
    )
    assert ReadingRequest.objects.filter(version=version, person=tech).exists()


@pytest.mark.parametrize("side", ["actor", "member"])
def test_join_after_account_deactivation_rereads_who_can_take_part(
    assigned_document, team, lead, tech, make_user, side
):
    _, version = assigned_document
    owner = make_user("deactivation-owner", "admin", is_staff=True, is_superuser=True)
    leaving = lead if side == "actor" else tech
    fingerprint = deactivation.fingerprint(deactivation.holdings(leaving.pk))

    def join():
        expected = PermissionDenied if side == "actor" else ValidationError
        with pytest.raises(expected):
            teams.add_member(actor=lead, team=team, user=tech)

    with overlapping(join) as start_join:
        with transaction.atomic():
            deactivation.deactivate(
                actor=owner, account_id=leaving.pk, reason="Rotation ended.", drawn=fingerprint
            )
            assert not start_join().done()
    assert not TeamMembership.objects.filter(user=tech, team=team).exists()
    assert not ReadingRequest.objects.filter(person=tech, version=version).exists()
    assert not AuditEvent.objects.filter(action="team.member_added").exists()


def test_breach_job_defers_a_held_team_then_includes_its_new_lead(
    assigned_document, team, lead, tech, admin, category, settings
):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.PUBLIC_URL = "https://example.invalid"
    ticket = new_request(admin, category, team=team)
    now = timezone.now()
    RequestClock.objects.update_or_create(
        request=ticket, defaults={"first_response_due_at": now - timedelta(hours=1)}
    )
    system_account()
    with overlapping(partial(notice_breaches, now)) as job:
        with transaction.atomic():
            teams.add_member(actor=lead, team=team, user=tech, is_lead=True)
            result = job()
            assert result.done() and result.result()["busy"] == 1
    assert notice_breaches(now)["notices"] == 1
    notice = Notice.objects.get(topic="desk.breach", object_id=ticket.pk)
    assert notice.recipient_id == tech.pk and notice.data["role"] == "lead"
    assert ReadingRequest.objects.filter(version=assigned_document[1], person=tech).exists()


def test_desk_notice_delivery_defers_a_team_change_then_sends_once(
    assigned_document, team, tech, agent, lead, category, settings
):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.PUBLIC_URL = "https://example.invalid"
    teams.add_member(actor=lead, team=team, user=agent)
    ticket = new_request(lead, category, team=team, assignee=agent)
    # A due, recorded assignment notice. Delivery uses the application's normal row holds.
    with transaction.atomic():
        notice = outbox.record(
            recipient=agent,
            topic="desk.request",
            object_id=ticket.pk,
            reference=ticket.number,
            events=["assigned"],
        )
    with overlapping(partial(outbox.attempt, notice.pk)) as send:
        with transaction.atomic():
            teams.add_member(actor=lead, team=team, user=tech)
            deferred = send()
            assert deferred.done() and deferred.result() == "busy"
    waiting = fresh(notice)
    assert waiting.status == NoticeStatus.WAITING and waiting.attempts == 0
    assert outbox.attempt(notice.pk, now=waiting.next_attempt_at) == "sent"
    assert fresh(notice).attempts == 1


def test_ownership_edit_assignment_and_join_leave_one_request_after_the_stale_form_is_reopened(
    module_on, lead, admin, team, tech, director, pdf
):
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue

    from teams.models import Team

    from .test_concurrency import in_thread
    from .test_review_reviews_round1_concurrent import backend_pid, wait_for_blocker

    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    target = Team.objects.create(name="Receiving", slug="receiving")
    revision = fresh(document).revision
    assigning_pid, joining_pid = Queue(), Queue()

    def assign_from_old_form():
        assigning_pid.put(backend_pid())
        with pytest.raises(ValidationError, match=services.STALE):
            assign(lead, document, team=target, revision=revision)

    def join():
        joining_pid.put(backend_pid())
        return teams.add_member(actor=admin, user=tech, team=target)

    with ThreadPoolExecutor(2) as pool:
        with transaction.atomic():
            services.edit_document(
                actor=lead,
                document=document,
                title=document.title,
                owner_team=target,
                expected_revision=revision,
                reason="Correct the details of the synthetic document.",
            )
            assigning = pool.submit(in_thread(assign_from_old_form))
            first = assigning_pid.get(timeout=10)
            wait_for_blocker(first, backend_pid())
            joining = pool.submit(in_thread(join))
            wait_for_blocker(joining_pid.get(timeout=10), first)
        assigning.result(timeout=15)
        joining.result(timeout=15)
    assign(lead, document, team=target)
    assert fresh(document).owner_team_id == target.pk
    assert ReadingRequest.objects.filter(version=version, person=tech).count() == 1
    assert AuditEvent.objects.filter(action="document.reading_asked").count() == 1


def test_join_rechecks_member_after_an_administrator_removes_their_last_role(
    assigned_document, team, tech, lead, make_user
):
    from accounts.tests.test_confirm_identity import account_change

    from .conftest import PASSWORD
    from .test_reviews_round1_resolution import browser

    owner = make_user("account-editor", "admin", is_staff=True, is_superuser=True)
    editor = browser(owner)

    def join():
        with pytest.raises(ValidationError, match="Choose an active staff account"):
            teams.add_member(actor=lead, team=team, user=tech)

    with overlapping(join) as start:
        with transaction.atomic():
            assert (
                account_change(editor, tech, groups=[], confirm_password=PASSWORD).status_code
                == 302
            )
            assert not start().done()
    assert not fresh(tech).groups.exists()
    assert not TeamMembership.objects.filter(user=tech, team=team).exists()
    assert not ReadingRequest.objects.filter(version=assigned_document[1], person=tech).exists()


def test_a_supervisor_can_join_a_reading_team_while_taking_a_ticket_for_themselves(
    assigned_document, team, lead, admin, category
):
    from desk import services as desk
    from teams.models import Team

    old = Team.objects.create(name="Existing desk team", slug="old-desk")
    teams.add_member(actor=admin, team=old, user=lead)
    ticket = new_request(admin, category, team=old)
    with overlapping(partial(teams.add_member, actor=lead, team=team, user=lead)) as start_join:
        with transaction.atomic():
            desk.take(actor=lead, request=ticket, expected_revision=ticket.revision)
            assert not start_join().done()
    assert fresh(ticket).assignee_id == lead.pk
    assert ReadingRequest.objects.filter(version=assigned_document[1], person=lead).count() == 1


def test_audit_report_signer_can_join_the_team_named_in_the_signature(
    assigned_document, team, lead, make_audit, sup
):
    audit = make_audit(creator=lead, lead=lead)
    go(auditing.state_independence, lead, audit, reason="I did not perform the work under review.")
    go(auditing.start, lead, audit, reason="The audit team is ready.")
    with overlapping(partial(teams.add_member, actor=lead, team=team, user=sup)) as start_join:
        with transaction.atomic():
            signed = prepare_and_sign(lead, audit, signer=sup, summary="Synthetic review complete.")
            assert not start_join().done()
    assert auditing.report_sign_off(signed).signed_by_id == sup.pk
    assert TeamMembership.objects.filter(team=team, user=sup).exists()
    assert ReadingRequest.objects.filter(version=assigned_document[1], person=sup).count() == 1
