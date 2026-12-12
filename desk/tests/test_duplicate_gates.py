"""Closing a duplicate retains the ticket's closure checks and side effects."""

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from approvals import client_workflow, workflow
from approvals.models import State
from core.models import AuditEvent
from desk import services
from desk.models import ServiceRequest, Status
from jobs.models import Notice
from routing.models import Event, Outcome, RuleRun
from routing.services import create_rule
from service_levels.models import RequestClock, ServiceTarget
from ticket_tasks import services as tasks
from work_time import policy
from work_time import services as work_time

from .test_contract import new_request
from .test_ticket_actions import change, decide

pytestmark = pytest.mark.django_db


@pytest.fixture
def pair(agent, category, clinic):
    source = new_request(agent, category, client=clinic, subject="Second report of a delay")
    continuing = new_request(agent, category, client=clinic, subject="First report of a delay")
    return source, continuing


def _mark(actor, source, continuing):
    return change(
        source,
        services.mark_duplicate,
        actor,
        continuing=continuing,
        continuing_revision=continuing.revision,
        reason="Both calls describe the same delay.",
    )


def test_duplicate_complaint_requires_a_review_that_still_counts(pair, make_user, join):
    source, continuing = pair
    decider = make_user("complaint_decider", "supervisor")
    reviewer = make_user("first_complaint_reviewer", "supervisor")
    independent = make_user("independent_complaint_reviewer", "supervisor")
    join(reviewer, source.team)
    change(source, services.set_complaint, decider, is_complaint=True, reason="Repeated delay")
    decide(source, decider)

    with pytest.raises(ValidationError, match="supervisor has reviewed"):
        _mark(decider, source, continuing)

    change(source, services.review_complaint, reviewer, note="Reviewed the decision.")
    change(source, services.assign, decider, team=source.team, assignee=reviewer)
    with pytest.raises(ValidationError, match="new review"):
        _mark(decider, source, continuing)
    assert (source.status, source.duplicate_of_id) == (Status.OPEN, None)

    change(source, services.review_complaint, independent, note="Confirmed independently.")
    closed = _mark(decider, source, continuing)
    assert (closed.status, closed.duplicate_of_id) == (Status.CLOSED, continuing.pk)
    assert closed.complaint_review.reviewed_by_id == independent.pk


def test_duplicate_with_an_outstanding_task_must_finish_it_first(pair, agent, join):
    source, continuing = pair
    join(agent, source.team)
    task = tasks.add(
        actor=agent,
        ticket=source,
        expected_revision=source.revision,
        title="Confirm when the dispatch office called",
        team=source.team,
    )

    with pytest.raises(ValidationError, match="Finish or cancel all tasks"):
        _mark(agent, source, continuing)

    tasks.finish(
        actor=agent,
        ticket=source,
        task_id=task.pk,
        expected_revision=source.revision,
        outcome="done",
        result="Confirmed the call time.",
    )
    closed = _mark(agent, source, continuing)
    assert closed.status == Status.CLOSED
    assert closed.tasks.get(pk=task.pk).outcome == "done"
    assert not continuing.tasks.exists()


def test_duplicate_requires_recorded_time_when_the_policy_applies(pair, agent, make_user):
    source, continuing = pair
    admin = make_user("time_policy_admin", "admin")
    policy.update(
        actor=admin, mode="all", categories=(), expected_revision=1, reason="Track desk time"
    )

    with pytest.raises(ValidationError, match="Record time worked"):
        _mark(agent, source, continuing)

    row = work_time.record(
        actor=agent,
        ticket=source,
        expected_revision=source.revision,
        worked_on=timezone.localdate(),
        minutes=3,
    )
    closed = _mark(agent, source, continuing)
    assert closed.status == Status.CLOSED
    assert closed.time_entries.get(pk=row.pk).minutes == 3
    assert not continuing.time_entries.exists()


def test_duplicate_with_a_waiting_approval_must_end_it_first(pair, agent, make_user):
    source, continuing = pair
    source = client_workflow.request_change(
        actor=agent,
        ticket=source,
        expected_revision=source.revision,
        name="Confirm an afternoon callback",
        instructions="Confirm that we can call after lunch.",
    )
    pending = source.approval_states.get(state=State.WAITING)

    with pytest.raises(ValidationError, match="A decision is still needed"):
        _mark(agent, source, continuing)

    pending.refresh_from_db()
    assert pending.state == State.WAITING
    supervisor = make_user("approval_supervisor", "supervisor")
    workflow.withdraw(
        actor=supervisor,
        ticket=source,
        expected_revision=source.revision,
        attempt_id=pending.attempt_id,
        reason="The existing ticket has the callback details.",
    )
    closed = _mark(agent, source, continuing)
    assert closed.status == Status.CLOSED
    assert closed.approval_states.get(pk=pending.pk).state == State.WITHDRAWN
    assert not continuing.approval_states.exists()


@pytest.fixture
def status_rule(make_user):
    return create_rule(
        actor=make_user("automation_admin", "admin"),
        name="Review a closed report",
        event=Event.STATUS,
        conditions={
            "all": [
                {"field": "from.status", "op": "eq", "value": Status.OPEN},
                {"field": "to.status", "op": "eq", "value": Status.CLOSED},
            ]
        },
        priority="high",
        note="Add follow-up instructions.",
        reason="Track closure handling",
    )


@pytest.fixture
def clocked_pair(agent, category, clinic):
    ServiceTarget.objects.create(name="Respond to delays", category=category, resolution_minutes=60)
    return (
        new_request(agent, category, client=clinic),
        new_request(agent, category, client=clinic),
    )


def test_duplicate_dispatches_one_closed_status_run_and_stops_only_its_clock(
    agent, clocked_pair, status_rule
):
    source, continuing = clocked_pair
    open_clock = RequestClock.objects.get(request=continuing)
    assert open_clock.resolution_due_at and open_clock.resolution_met_at is None

    closed = _mark(agent, source, continuing)

    run = closed.rule_runs.get()
    assert (run.rule, run.event, run.outcome) == (status_rule, Event.STATUS, Outcome.CLOSED)
    assert run.matched and not run.noted
    assert closed.priority == source.priority
    assert closed.clock.resolution_met_at >= closed.closed_at
    assert not continuing.rule_runs.exists()
    continuing_clock = RequestClock.objects.get(request=continuing)
    assert continuing_clock.resolution_met_at is None
    assert continuing_clock.resolution_due_at == open_clock.resolution_due_at


def test_failed_status_run_rolls_back_both_tickets_and_their_history(
    agent, clocked_pair, status_rule, monkeypatch
):
    source, continuing = clocked_pair
    tickets = ServiceRequest.objects.filter(pk__in=(source.pk, continuing.pk)).order_by("pk")
    clocks = RequestClock.objects.filter(request__in=tickets).order_by("pk")
    before_tickets = list(tickets.values())
    before_clocks = list(clocks.values())
    before_entries = [
        list(ticket.entries.values_list("pk", flat=True)) for ticket in (source, continuing)
    ]
    before_audit = AuditEvent.objects.count()
    before_notices = Notice.objects.count()
    write_run = RuleRun.objects.bulk_create

    def fail_after_writing_run(rows):
        write_run(rows)
        raise RuntimeError("Could not finish recording the status rule run")

    with monkeypatch.context() as patch:
        patch.setattr(RuleRun.objects, "bulk_create", fail_after_writing_run)
        with pytest.raises(RuntimeError, match="Could not finish recording"):
            _mark(agent, source, continuing)

    assert list(tickets.values()) == before_tickets
    assert list(clocks.values()) == before_clocks
    assert [
        list(ticket.entries.values_list("pk", flat=True)) for ticket in (source, continuing)
    ] == before_entries
    assert AuditEvent.objects.count() == before_audit
    assert Notice.objects.count() == before_notices
    assert not RuleRun.objects.filter(rule=status_rule).exists()

    closed = _mark(agent, source, continuing)
    assert (closed.status, closed.duplicate_of_id) == (Status.CLOSED, continuing.pk)
    assert closed.rule_runs.get().outcome == Outcome.CLOSED


def test_related_ids_support_scope_checks_without_rendering_as_history_fields(
    client, pair, make_user
):
    source, continuing = pair
    supervisor = make_user("history_supervisor", "supervisor")
    _mark(supervisor, source, continuing)

    timeline_event = continuing.entries.get(event_action="duplicate_linked")
    assert timeline_event.event_data == {"duplicate_id": source.pk}
    client.force_login(supervisor)
    destination = client.get(reverse("desk:request-detail", args=[continuing.pk]))
    assert destination.status_code == 200
    ticket_link = reverse("desk:request-detail", args=[source.pk])
    assert f'href="{ticket_link}">{source.number}</a>' in destination.content.decode()
    assert "duplicate_id" not in destination.content.decode()

    for ticket, action, reference, related in (
        (source, "request.status_changed", "duplicate_of_id", continuing),
        (continuing, "request.duplicate_linked", "duplicate_id", source),
    ):
        history = client.get(reverse("desk:request-history", args=[ticket.pk]))
        assert history.status_code == 200
        (event,) = [event for event in history.context["events"] if event.action == action]
        assert event.after[reference] == related.pk
        assert all(label == "Status" for label, _, _ in event.changes)
        assert reference not in history.content.decode()
