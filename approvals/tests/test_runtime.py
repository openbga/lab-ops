"""Approval workflow through the real staff, portal, correction and status service boundaries."""

# ruff: noqa: F811 - shared request form fixtures
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor

from approvals import eligibility, workflow
from approvals.models import Attempt, Current, End, Outcome, Slot, State, Step
from approvals.selectors import work_tickets
from core.models import AuditEvent
from desk import services as desk
from desk.models import ServiceRequest, Status
from desk.selectors import staff_requests
from jobs.models import Notice
from region_access.models import RegionGrant, RegionPolicy
from request_forms.models import RequestTemplate
from request_forms.services import correct_values
from request_forms.tests.conftest import (  # noqa: F401
    admin,
    agent,
    catalog,
    clinic,
    definition_of,
    group,
    logistics,
    make_user,
    pickup,
    pickup_category,
    portal_user,
)
from request_forms.tests.test_values import current, portal_raise, staff_raise
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.django_db


def step(template, position, *people, **options):
    record = Step.objects.create(
        template=template,
        position=position,
        key=f"review-{position}",
        name=f"Review {position}",
        instructions="Review the shipping request.",
        **options,
    )
    record.people.add(*people)
    return record


def threshold(template):
    number = template.fields.get(key="count")
    return {
        "all": [{"field": f"answer.{number.pk}", "op": "gte", "value": "3", "kind": number.kind}]
    }


def states(ticket):
    return list(ticket.approval_states.order_by("slot__position").values_list("state", flat=True))


def waiting(ticket):
    return ticket.approval_attempts.get(current__state=State.WAITING)


def asked(attempt):
    notices = Notice.objects.filter(
        topic="approvals.decision",
        object_id=attempt.ticket_id,
        events=["approval_asked"],
        data={"attempt": attempt.pk},
    )
    return list(notices.order_by("recipient_id").values_list("recipient_id", flat=True))


def details(ticket, actor, attempt=None):
    return dict(
        actor=actor,
        ticket=ticket,
        expected_revision=ticket.revision,
        attempt_id=(attempt or waiting(ticket)).pk,
    )


def correct(ticket, actor, **values):
    old = current(ticket)
    correct_values(
        actor=actor,
        request=ticket,
        expected_definition=definition_of(ticket),
        values=values,
        reason="Updated shipping instructions.",
        expected={key: old[key].pk if key in old else None for key in values},
    )
    ticket.refresh_from_db()


def resolve(ticket, actor):
    return desk.change_status(
        actor=actor,
        request=ticket,
        expected_revision=ticket.revision,
        status=Status.RESOLVED,
        summary="Completed shipping.",
    )


def test_portal_plan_frozen_and_history_at_decision(pickup, portal_user, agent, admin):
    first = step(pickup, 1, agent, target_hours=5)
    step(pickup, 2, admin)
    step(pickup, 3, preset=True)
    ticket = portal_raise(portal_user, pickup, {"count": 1})
    assert states(ticket) == ["waiting", "queued"]
    ask = waiting(ticket)
    assert asked(ask) == [agent.pk]
    assert ask.due_at == ask.asked_at + timedelta(hours=5)
    assert ticket.approval_attempts.get(state="queued").asked_at is None
    first.name = "Changed plan"
    first.save()
    first.people.set([admin])
    assert ask.slot.name == "Review 1"
    assert list(eligibility.approvers(ask)) == [agent]
    with pytest.raises(ValidationError, match="decision"):
        resolve(ticket, admin)
    for invalid in ["changes", "declined", "withdrawn", "superseded", "other"]:
        with pytest.raises(ValidationError):
            workflow.decide(**details(ticket, agent), outcome=invalid, reason=" ")
    reason = "PRIVATE-SHIPPING-REASON"
    ticket = workflow.decide(**details(ticket, agent), outcome="changes", reason=reason)
    assert states(ticket) == ["changes", "waiting"]
    assert asked(waiting(ticket)) == [admin.pk]
    decision = ask.end
    assert decision.reason == reason and decision.actor == agent
    assert decision.ticket_revision == ticket.revision
    assert decision.answer_ids == [current(ticket)["count"].pk]
    audit = AuditEvent.objects.get(action="request.approval.decided")
    assert audit.after == {"attempt_id": ask.pk, "step_key": "review-1", "outcome": "changes"}
    assert reason not in str(ticket.entries.values_list("event_data", flat=True))
    correct(ticket, admin, count=2)
    assert current(ticket)["count"].pk not in decision.answer_ids
    assert states(ticket) == ["changes", "waiting"]
    ticket = workflow.decide(**details(ticket, admin), outcome="approved")
    assert states(ticket) == ["changes", "approved"]
    ticket = resolve(ticket, admin)
    with pytest.raises(ValidationError, match="Reopen"):
        workflow.ask_again(**details(ticket, admin, ask), reason="Appeal")


def test_correct_earlier_skip_preserves_old_wait_and_cleared_row(pickup, agent, admin):
    step(pickup, 1, admin, conditions=threshold(pickup), target_hours=8)
    step(pickup, 2, admin)
    ticket = staff_raise(agent, pickup, {"count": 2})
    assert states(ticket) == ["skipped", "waiting"]
    skip = ticket.approval_attempts.get(state="skipped")
    assert skip.answer_ids == [current(ticket)["count"].pk]
    second = waiting(ticket)
    correct(ticket, agent, courier="Route 2")
    assert ticket.approval_attempts.count() == 2
    correct(ticket, agent, count=3)
    assert states(ticket) == ["waiting", "queued"]
    assert second.end.outcome == Outcome.SUPERSEDED
    assert second.end.reason == workflow.EARLIER
    first = waiting(ticket)
    assert first.slot.position == 1
    correct(ticket, agent, count=4)
    assert waiting(ticket) == first
    correct(ticket, agent, count=None)
    assert states(ticket) == ["skipped", "waiting"]
    assert first.end.outcome == Outcome.SUPERSEDED
    assert waiting(ticket) != second
    cleared = current(ticket)["count"]
    assert cleared.value is None
    assert ticket.approval_states.get(state="skipped").attempt.answer_ids == [cleared.pk]
    assert not End.objects.filter(attempt=skip).exists()
    ticket = workflow.decide(**details(ticket, admin), outcome="approved")
    assert states(ticket) == ["skipped", "approved"]
    correct(ticket, agent, count=3)
    assert states(ticket) == ["waiting", "approved"]


def test_decline_appeal_and_withdrawal(pickup, agent, admin, make_user):
    reviewer = make_user("shipping", "technical")
    step(pickup, 1, reviewer, conditions=threshold(pickup), target_hours=1)
    step(pickup, 2, reviewer)
    ticket = staff_raise(agent, pickup, {"count": 3})
    first = waiting(ticket)
    ticket = workflow.decide(**details(ticket, reviewer), outcome="declined", reason="Capacity")
    assert states(ticket) == ["declined", "stopped"]
    correct(ticket, agent, count=1)
    with pytest.raises(ValidationError, match="no longer"):
        workflow.ask_again(**details(ticket, reviewer, first), reason="Review the change")
    correct(ticket, agent, count=5)
    with pytest.raises(PermissionDenied):
        workflow.ask_again(**details(ticket, agent, first), reason="Try again")
    with pytest.raises(ValidationError, match="reason"):
        workflow.ask_again(**details(ticket, reviewer, first), reason="")
    ticket = workflow.ask_again(**details(ticket, reviewer, first), reason="Room available")
    again = waiting(ticket)
    assert again.reason == "Room available"
    assert again.due_at > first.due_at
    assert states(ticket) == ["waiting", "queued"]
    assert first.end.outcome == "declined"
    with pytest.raises(PermissionDenied):
        workflow.withdraw(**details(ticket, reviewer), reason="No longer needed")
    with pytest.raises(ValidationError, match="reason"):
        workflow.withdraw(**details(ticket, admin), reason="")
    ticket = workflow.withdraw(**details(ticket, admin), reason="No longer needed")
    assert states(ticket) == ["withdrawn", "stopped"]
    assert again.end.reason == "No longer needed"
    assert resolve(ticket, admin).status == Status.RESOLVED


def test_internal_raiser_and_revoked_members_cannot_decide(pickup, agent, make_user):
    team = Team.objects.create(name="Shipping", slug="shipping")
    former = make_user("former", "technical")
    member = TeamMembership.objects.create(team=team, user=former)
    step(pickup, 1, agent, team=team)
    ticket = staff_raise(agent, pickup, {"count": 1})
    ask = waiting(ticket)
    assert list(eligibility.approvers(ask)) == [former]
    assert asked(ask) == [former.pk]
    assert not eligibility.assigned(agent).exists()
    with pytest.raises(PermissionDenied):
        workflow.decide(**details(ticket, agent), outcome="approved")
    member.delete()
    assert not eligibility.approvers(ask).exists()
    with pytest.raises(PermissionDenied):
        workflow.decide(**details(ticket, former), outcome="approved")
    assert waiting(ticket) == ask
    TeamMembership.objects.create(team=team, user=former)
    team.is_active = False
    team.save()
    assert not eligibility.approvers(ask).exists()
    assert not eligibility.assigned(former).exists()


@pytest.mark.parametrize("restricted", [False, True])
def test_temporary_access_only_for_ordinary_work(pickup, admin, agent, restricted):
    pickup.category.is_restricted = restricted
    pickup.category.save()
    step(pickup, 1, admin)
    RegionPolicy.objects.update_or_create(pk=1, defaults={"is_enabled": True})
    RegionGrant.objects.create(user=agent, granted_by=admin)
    ticket = staff_raise(agent, pickup, {"count": 1})
    ask = waiting(ticket)
    assert asked(ask) == ([] if restricted else [admin.pk])
    assert not staff_requests(admin).filter(pk=ticket.pk).exists()
    assert work_tickets(admin).filter(pk=ticket.pk).exists() is not restricted
    assert eligibility.approvers(ask).filter(pk=admin.pk).exists() is not restricted
    if restricted:
        with pytest.raises(ServiceRequest.DoesNotExist):
            workflow.decide(**details(ticket, admin), outcome="approved")
        RegionGrant.objects.create(user=admin, granted_by=admin)
    else:
        with pytest.raises(ServiceRequest.DoesNotExist):
            resolve(ticket, admin)
    workflow.decide(**details(ticket, admin), outcome="approved")
    assert not eligibility.assigned(admin).exists()
    assert work_tickets(admin).filter(pk=ticket.pk).exists() is restricted


def test_immutable_records_and_single_wait(pickup, agent, admin):
    step(pickup, 1, admin)
    step(pickup, 2, admin)
    ticket = staff_raise(agent, pickup, {"count": 1})
    with pytest.raises(IntegrityError), transaction.atomic():
        Current.objects.filter(ticket=ticket).update(state="waiting")
    workflow.decide(**details(ticket, admin), outcome="approved")
    for model in [Slot, Attempt, End]:
        table = connection.ops.quote_name(model._meta.db_table)
        for sql in [f"UPDATE {table} SET id = id", f"DELETE FROM {table}"]:
            with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(sql)


@pytest.mark.django_db(transaction=True)
def test_competing_decisions_commit_once(pickup, agent, admin, make_user):
    other = make_user("reviewer", "technical")
    step(pickup, 1, admin, other)
    ticket = staff_raise(agent, pickup, {"count": 1})
    ask = waiting(ticket)
    barrier = Barrier(2)

    def run(actor):
        try:
            barrier.wait(timeout=10)
            workflow.decide(**details(ticket, actor, ask), outcome="approved")
            return "approved"
        except ValidationError as exc:
            assert desk.STALE in exc.messages
            return "stale"
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(run, (admin, other))) == ["approved", "stale"]
    assert End.objects.filter(attempt=ask).count() == 1
    assert ticket.entries.filter(event_action="approval.decided").count() == 1


def publish(**options):
    from decision_tables.services import import_table, preview_import

    preview = preview_import(**options)
    return import_table(
        **options,
        expected_version=preview.expected_version,
        digest=preview.digest,
        reason="Shipping territory update",
    )


def test_published_table_pinned_across_corrections(pickup, agent, admin, make_user):
    number = pickup.fields.get(key="count")

    def version_for(user, table_id=None):
        return publish(
            actor=admin,
            name="Shipping review",
            table_id=table_id,
            template=pickup,
            purpose="approvers",
            content=f"answer.{number.pk},approvers\n2..4,{user.pk}\n".encode(),
        )

    reviewer = make_user("shipping", "technical")
    original = version_for(reviewer)
    step(pickup, 1, table=original.table)
    ticket = staff_raise(agent, pickup, {"count": 1})
    assert states(ticket) == ["skipped"]
    skipped = ticket.approval_attempts.get()
    assert skipped.slot.version == original and skipped.row_id is None
    assert skipped.answer_ids == [current(ticket)["count"].pk]
    latest = version_for(admin, original.table_id)
    reviewer.is_active = False
    reviewer.save()
    correct(ticket, agent, count=4)
    ask = waiting(ticket)
    assert ask.people_ids == [reviewer.pk]
    assert ask.row.version == original
    assert asked(ask) == []
    assert not eligibility.approvers(ask).exists()
    with pytest.raises(PermissionDenied):
        workflow.decide(**details(ticket, admin), outcome="approved")
    new = staff_raise(agent, pickup, {"count": 4})
    assert waiting(new).row.version == latest
    assert list(eligibility.approvers(waiting(new))) == [admin]


def test_database_rejects_routing_or_other_form_table_on_insert_and_update(pickup, admin):
    other = RequestTemplate.objects.create(
        key="supplies", name="Supplies", category=pickup.category
    )
    approval = publish(
        actor=admin,
        name="Shipping",
        purpose="approvers",
        template=pickup,
        content=f"priority,approvers\nhigh,{admin.pk}\n".encode(),
    ).table
    routing = publish(
        actor=admin,
        name="Routing",
        content=b"priority,set_priority\nhigh,urgent\n",
    ).table
    for table in (routing, approval):
        with pytest.raises(DatabaseError, match="own ticket form"), transaction.atomic():
            step(other, 1, table=table)
    configured = step(pickup, 1, table=approval)
    with pytest.raises(DatabaseError, match="own ticket form"), transaction.atomic():
        Step.objects.filter(pk=configured.pk).update(template=other)
    with pytest.raises(DatabaseError, match="own ticket form"), transaction.atomic():
        Step.objects.filter(pk=configured.pk).update(table=routing)


def test_decision_failure_rolls_back_event_and_wait(pickup, agent, admin, monkeypatch):
    step(pickup, 1, admin)
    step(pickup, 2, admin)
    ticket = staff_raise(agent, pickup, {"count": 1})
    ask = waiting(ticket)
    revision = ticket.revision

    def reject(*args, **kwargs):
        assert End.objects.filter(attempt=ask).exists()
        assert states(ticket) == ["approved", "queued"]
        raise ValidationError("Routing was busy.")

    monkeypatch.setattr(workflow.actions, "approval_decided", reject)
    with pytest.raises(ValidationError, match="busy"):
        workflow.decide(**details(ticket, admin), outcome="approved")
    ticket.refresh_from_db()
    assert ticket.revision == revision
    assert waiting(ticket) == ask and not End.objects.filter(attempt=ask).exists()
    assert not ticket.entries.filter(event_action="approval.decided").exists()
    assert not AuditEvent.objects.filter(action="request.approval.decided").exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["transfer", "correction", "deactivation"])
def test_decision_rereads_after_another_transaction(change, admin, pickup, make_user):
    from desk.tests.test_assignment_concurrency import _wait_until_blocked

    reviewer = make_user("shipping", "technical")
    if change == "transfer":
        pickup.category.is_restricted = True
        pickup.category.save()
        TeamMembership.objects.create(user=reviewer, team=pickup.category.default_team)
    step(pickup, 1, reviewer, conditions=threshold(pickup))
    ticket = staff_raise(admin, pickup, {"count": 3})
    ask = waiting(ticket)
    decision = details(ticket, reviewer, ask)

    def competing():
        try:
            workflow.decide(**decision, outcome="approved")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "deactivation":
                reviewer.is_active = False
                reviewer.save()
                expected = PermissionDenied
            else:
                ServiceRequest.objects.select_for_update().get(pk=ticket.pk)
                expected = (
                    ValidationError if change == "correction" else ServiceRequest.DoesNotExist
                )
            result = pool.submit(competing)
            assert _wait_until_blocked()
            if change == "correction":
                correct(ticket, admin, count=1)
            if change == "transfer":
                desk.assign(
                    actor=admin,
                    request=ticket,
                    expected_revision=ticket.revision,
                    team=Team.objects.create(slug="other", name="Other"),
                )
        with pytest.raises(expected):
            result.result(timeout=10)
    assert not ticket.entries.filter(event_action="approval.decided").exists()
    if change == "correction":
        assert states(ticket) == ["skipped"]
        assert ask.end.outcome == Outcome.SUPERSEDED
    else:
        assert waiting(ticket) == ask
        assert not eligibility.approvers(waiting(ticket)).exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_resolution_cannot_bypass_new_wait(admin, pickup, agent):
    from desk.tests.test_assignment_concurrency import _wait_until_blocked

    step(pickup, 1, admin, conditions=threshold(pickup))
    ticket = staff_raise(agent, pickup, {"count": 1})
    assert states(ticket) == ["skipped"]
    before = ServiceRequest.objects.get(pk=ticket.pk)

    def competing():
        try:
            resolve(before, agent)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            correct(ticket, agent, count=3)
            result = pool.submit(competing)
            assert _wait_until_blocked()
        with pytest.raises(ValidationError, match="changed"):
            result.result(timeout=10)
    with pytest.raises(ValidationError, match="decision"):
        resolve(ticket, agent)
    assert states(ticket) == ["waiting"]


def test_appeal_rechecks_skipped_and_stopped_steps_and_resumes_in_order(pickup, agent, admin):
    step(pickup, 1, admin)
    step(pickup, 2, admin, conditions=threshold(pickup))
    step(pickup, 3, admin)
    ticket = staff_raise(agent, pickup, {"count": 1})
    first = waiting(ticket)
    ticket = workflow.decide(**details(ticket, admin), outcome="declined", reason="No capacity")
    assert states(ticket) == ["declined", "skipped", "stopped"]
    correct(ticket, agent, count=3)
    ticket = workflow.ask_again(**details(ticket, admin, first), reason="New shipment details")
    assert states(ticket) == ["waiting", "queued", "queued"]
    first_again = waiting(ticket)
    ticket = workflow.decide(**details(ticket, admin), outcome="approved")
    second = waiting(ticket)
    assert second.slot.position == 2
    ticket = workflow.ask_again(**details(ticket, admin, first_again), reason="Another check")
    assert states(ticket) == ["waiting", "queued", "queued"]
    assert second.end.outcome == "superseded"
    assert first.end.outcome == "declined"
    assert first_again.end.outcome == "approved"
    for position in [1, 2, 3]:
        assert waiting(ticket).slot.position == position
        ticket = workflow.decide(**details(ticket, admin), outcome="approved")
    assert states(ticket) == ["approved", "approved", "approved"]


@pytest.mark.django_db(transaction=True)
def test_reversal_preserves_step_definitions_and_ticket_history(pickup, admin, agent):
    # Keep all unrelated migrations and objects intact across each reversal attempt.
    with transaction.atomic():
        MigrationExecutor(connection).migrate([("approvals", None)])
        assert "approvals_step" not in connection.introspection.table_names()
        transaction.set_rollback(True)

    configured = step(pickup, 1, admin)
    with pytest.raises(IrreversibleError, match="configured"), transaction.atomic():
        MigrationExecutor(connection).migrate([("approvals", None)])
    assert Step.objects.get() == configured

    ticket = staff_raise(agent, pickup, {"count": 1})
    ask = waiting(ticket)
    with pytest.raises(IrreversibleError, match="history"), transaction.atomic():
        MigrationExecutor(connection).migrate([("approvals", "0001_initial")])
    assert waiting(ticket) == ask


def test_decision_notice_tracks_whole_plan_and_batches_reply(pickup, agent, admin, portal_user):
    from desk import notifications

    step(pickup, 1, agent)
    step(pickup, 2, admin)
    ticket = portal_raise(portal_user, pickup, {"count": 2})
    notices = Notice.objects.filter(
        topic=notifications.TOPIC, object_id=ticket.pk, recipient=portal_user
    )
    initial = notices.get()
    assert initial.events == ["approval_waiting"]
    ticket = workflow.decide(**details(ticket, agent), outcome="approved")
    assert notices.count() == 1
    second = waiting(ticket)
    ticket = workflow.decide(
        **details(ticket, admin),
        outcome="declined",
        reason="Internal schedule conflict",
        reply="Please try again on Thursday.",
    )
    assert notices.count() == 2
    decline = notices.exclude(pk=initial.pk).get()
    assert decline.events == ["approval_declined", "reply"]
    assert notifications.prepare_request_notice(initial) is None
    message = notifications.prepare_request_notice(decline)
    assert message.event == "approval_declined"
    for private in ("Internal schedule conflict", "Thursday", "Review 2", admin.username):
        assert private not in message.body
        assert private not in str(decline.data)
    ticket = workflow.ask_again(**details(ticket, admin, second), reason="Schedule changed")
    assert states(ticket) == ["approved", "waiting"]
    assert notices.filter(events=["approval_waiting"]).count() == 2
    # A later retry can still announce the visible reply, but the decline is stale.
    assert notifications.prepare_request_notice(decline).event == "reply"


def test_correction_completes_the_plan_and_starts_delayed_work_once(
    pickup, agent, admin, portal_user
):
    from ticket_tasks.models import Recipe

    step(pickup, 1, agent)
    step(pickup, 2, admin, conditions=threshold(pickup))
    Recipe.objects.create(
        template=pickup, key="confirm", title="Confirm address", after_approval=True
    )
    ticket = portal_raise(portal_user, pickup, {"count": 4})
    ticket = workflow.decide(**details(ticket, agent), outcome="approved")
    assert states(ticket) == ["approved", "waiting"]
    assert not ticket.tasks.exists()
    correct(ticket, agent, count=2)
    assert states(ticket) == ["approved", "skipped"]
    task = ticket.tasks.get()
    assert task.title == "Confirm address"
    assert Notice.objects.get(
        recipient=portal_user, object_id=ticket.pk, events=["approval_approved"]
    )
    correct(ticket, agent, count=4)
    assert states(ticket) == ["approved", "waiting"]
    workflow.decide(**details(ticket, admin), outcome="approved")
    assert ticket.tasks.get() == task


def test_unneeded_steps_alone_never_count_as_an_approval(pickup, agent, admin, portal_user):
    from ticket_tasks.models import Recipe

    step(pickup, 1, admin, conditions=threshold(pickup))
    Recipe.objects.create(
        template=pickup, key="confirm", title="Confirm address", after_approval=True
    )
    ticket = portal_raise(portal_user, pickup, {"count": 4})
    correct(ticket, agent, count=2)
    assert states(ticket) == ["skipped"]
    assert not ticket.tasks.exists()
    assert not Notice.objects.filter(
        recipient=portal_user, object_id=ticket.pk, events=["approval_approved"]
    ).exists()


def test_retry_drops_an_approver_who_left_the_team(pickup, agent, make_user):
    from approvals import notices

    team = Team.objects.create(name="Dispatch", slug="dispatch")
    member = make_user("dispatcher", "technical")
    membership = TeamMembership.objects.create(team=team, user=member)
    step(pickup, 1, team=team)
    ticket = staff_raise(agent, pickup, {"count": 1})
    notice = Notice.objects.get(topic=notices.TOPIC, object_id=ticket.pk, recipient=member)
    assert notices.prepare(notice).event == "approval_asked"
    membership.delete()
    assert notices.prepare(notice) is None


def test_approval_notice_and_reminder_history_have_distinct_scope(pickup, agent, make_user):
    from approvals import notices
    from approvals.reminders import notice_reminders
    from audit_review.models import Source
    from audit_review.sources import ReviewScope, records_for
    from teams.models import TeamPolicy

    approver = make_user("reviewer", "technical")
    step(pickup, 1, approver, reminder_hours=1)
    ticket = staff_raise(agent, pickup, {"count": 1})
    TeamPolicy.objects.create(is_enabled=True)
    notice = Notice.objects.get(topic=notices.TOPIC, recipient=approver)
    assert notices.prepare(notice).event == "approval_asked"
    later = waiting(ticket).asked_at + timedelta(hours=1)
    assert notice_reminders(now=later)["reminders"] == 1
    reminder = Notice.objects.get(topic=notices.TOPIC, events=["approval_reminder"])
    assert notices.prepare(reminder).to == approver.email
    changes = records_for(Source.CHANGES, ReviewScope(approver)).filter(action="approval.reminded")
    assert not changes.exists()
    RegionPolicy.objects.create(is_enabled=True)
    assert notices.prepare(notice) is None
    assert notices.prepare(reminder) is None
    TeamMembership.objects.create(team=ticket.team, user=approver)
    assert changes.exists()
    assert notices.prepare(reminder).to == approver.email
