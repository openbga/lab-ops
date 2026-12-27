"""Ticket saves dispatch exactly the events they commit, in the same transaction."""

# Pytest resolves the imported request-form fixtures by name.
# ruff: noqa: F811
from datetime import timedelta

import pytest
from django.contrib.messages import get_messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import Deactivation
from accounts.tests.test_confirm_identity import page_data
from accounts.tests.test_deactivation import PASSWORD, change_url, make_owner
from core.models import AuditEvent
from desk import services
from desk.jobs import close_resolved_tickets
from desk.models import EntryKind, ServiceRequest, Status
from desk.tests.test_contract import new_request, selection
from jobs.models import JobSettings, Notice
from request_forms import services as forms
from request_forms.models import PatientReason
from request_forms.tests.conftest import (  # noqa: F401
    admin,
    agent,
    capable,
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
from request_forms.tests.test_values import current, staff_raise
from routing.actor import system_account_id
from routing.models import Event, Outcome, RuleRun
from routing.services import create_rule
from service_levels.models import ServiceTarget
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership
from teams.services import remove_member

pytestmark = pytest.mark.django_db


def rule(admin, event, *tests, **actions):
    return create_rule(
        actor=admin,
        name=event.label,
        event=event,
        conditions={"all": list(tests)},
        reason="Test ticket handling",
        **actions,
    )


def equals(field, value):
    return {"field": field, "op": "eq", "value": str(value)}


def runs(ticket):
    return list(ticket.rule_runs.order_by("pk").values_list("event", "outcome"))


@pytest.mark.parametrize("outcome", ["approved", "changes", "declined"])
def test_approval_uses_one_rule_pass_with_the_pinned_key(
    admin, agent, pickup, monkeypatch, outcome
):
    from approvals import workflow
    from approvals.models import Step
    from service_levels import hooks

    team = Team.objects.create(name="Office", slug="office")
    step = Step.objects.create(template=pickup, key="review", name="Dispatch review", position=1)
    step.people.add(admin)
    rule(admin, Event.ASSIGNED, note="Another assignment")
    rule(admin, Event.PRIORITY, priority="low")
    rule(
        admin,
        Event.APPROVAL,
        equals("approval_step", "review"),
        equals("approval_outcome", outcome),
        priority="urgent",
        team=team,
        note="Decision recorded.",
    )
    rule(admin, Event.APPROVAL, equals("priority", "urgent"), priority="low")
    ticket = staff_raise(agent, pickup, {"count": 1})
    step.active = False
    step.save(update_fields=["active"])
    attempt = ticket.approval_attempts.get()
    arguments = dict(
        actor=admin,
        ticket=ticket,
        expected_revision=1,
        attempt_id=attempt.pk,
        reason="Office decision",
    )
    monkeypatch.setattr(
        hooks, "request_changed", lambda *a, **kw: pytest.fail("Premature clock update")
    )
    with pytest.raises(ValidationError):
        workflow.decide(**arguments, outcome="withdrawn")
    assert not ticket.rule_runs.exists()
    ticket = workflow.decide(**arguments, outcome=outcome)
    assert (ticket.team, ticket.priority, ticket.revision) == (team, "urgent", 2)
    assert (attempt.end.actor, attempt.end.outcome) == (admin, outcome)
    ticket.refresh_from_db()
    assert (ticket.team, ticket.priority, ticket.revision) == (team, "urgent", 2)
    assert runs(ticket) == [(Event.APPROVAL, Outcome.APPLIED), (Event.APPROVAL, Outcome.UNMATCHED)]
    assert (
        ticket.entries.filter(body="Decision recorded.", author_id=system_account_id()).count() == 1
    )


@pytest.mark.parametrize("final", ["normal", "low"])
def test_only_final_priority_recalculates_the_clock(
    agent, admin, pickup_category, monkeypatch, final
):
    ServiceTarget.objects.create(
        name="Standard", first_response_minutes=120, resolution_minutes=180
    )
    ServiceTarget.objects.create(
        name="Fast", priority="high", first_response_minutes=10, resolution_minutes=15
    )
    ticket = new_request(agent, pickup_category, channel="email")
    rule(admin, Event.PRIORITY, equals("to.priority", "high"), priority=final)
    monkeypatch.setattr(timezone, "now", lambda: ticket.created_at + timedelta(minutes=30))
    services.update_properties(
        actor=agent, request=ticket, expected_revision=1, category=pickup_category, priority="high"
    )
    ticket.refresh_from_db()
    assert ticket.priority == final
    assert not ticket.clock.first_response_missed
    assert not ticket.clock.resolution_missed
    assert ticket.clock.first_response_due_at == ticket.created_at + timedelta(minutes=120)


@pytest.mark.parametrize("redirected", [True, False])
def test_assignment_notice_uses_final_team_and_assignee(admin, agent, pickup_category, redirected):
    pickup_category.is_restricted = not redirected
    pickup_category.save(update_fields=["is_restricted"])
    ticket = new_request(admin, pickup_category)
    target = Team.objects.create(name="Receiving", slug="receiving")
    TeamMembership.objects.create(team=target, user=agent)
    if redirected:
        rule(admin, Event.ASSIGNED, team=ticket.team)
    services.assign(
        actor=admin, request=ticket, expected_revision=ticket.revision, team=target, assignee=agent
    )
    ticket.refresh_from_db()
    notices = Notice.objects.filter(object_id=ticket.pk, recipient=agent, events=["assigned"])
    if redirected:
        assert ticket.assignee is None
        assert not notices.exists()
    else:
        assert ticket.assignee == agent
        assert notices.count() == 1


def test_one_pass_for_combined_edit_sees_original_changes_and_selects_final_clock(
    agent, admin, pickup_category
):
    ticket = new_request(agent, pickup_category)
    other = RequestCategory.objects.create(
        key="return", name="Return", parent=pickup_category.parent
    )
    next_team = Team.objects.create(name="Returns", slug="returns")
    target = ServiceTarget.objects.create(
        name="Urgent returns", category=other, priority="urgent", resolution_minutes=15
    )
    rule(
        admin,
        Event.PRIORITY,
        equals("from.priority", "normal"),
        equals("to.priority", "high"),
        priority="urgent",
    )
    rule(
        admin,
        Event.CATEGORY,
        equals("from.category", pickup_category.pk),
        equals("to.category", other.pk),
        equals("priority", "high"),
        team=next_team,
    )
    rule(admin, Event.ASSIGNED, note="An assignment by a person")

    saved = services.update_properties(
        actor=agent, request=ticket, expected_revision=1, category=other, priority="high"
    )
    assert (saved.team, saved.priority, saved.revision) == (next_team, "urgent", 2)
    ticket.refresh_from_db()
    assert (ticket.team, ticket.priority, ticket.clock.target) == (next_team, "urgent", target)
    assert runs(ticket) == [(Event.PRIORITY, Outcome.APPLIED), (Event.CATEGORY, Outcome.APPLIED)]
    assert set(ticket.rule_runs.values_list("actor_id", flat=True)) == {system_account_id()}

    services.update_properties(
        actor=agent, request=ticket, expected_revision=2, category=other, priority="low"
    )
    assert runs(ticket)[2:] == [(Event.PRIORITY, Outcome.UNMATCHED)]


def test_staff_entry_and_client_replies_only_dispatch_their_actual_changes(
    agent, admin, portal_user, pickup_category
):
    ticket = new_request(portal_user, pickup_category)
    rule(admin, Event.CLIENT_REPLY, note="Review the reply")
    rule(
        admin,
        Event.STATUS,
        equals("from.status", Status.WAITING_CLIENT),
        equals("to.status", Status.OPEN),
        priority="urgent",
    )

    def reply(user, revision, status=None):
        return services.add_entry(
            actor=user,
            request=ticket,
            expected_revision=revision,
            kind=EntryKind.REPLY,
            body="Pickup details",
            new_status=status,
        )

    reply(agent, 1, Status.OPEN)
    assert not runs(ticket)
    reply(agent, 2, Status.WAITING_CLIENT)
    assert runs(ticket) == [(Event.STATUS, Outcome.UNMATCHED)]
    entry = reply(portal_user, 3)
    assert (entry.request.revision, entry.request.priority) == (4, "urgent")
    assert runs(ticket)[1:] == [
        (Event.CLIENT_REPLY, Outcome.APPLIED),
        (Event.STATUS, Outcome.APPLIED),
    ]
    reply(portal_user, 4)
    assert runs(ticket)[3:] == [(Event.CLIENT_REPLY, Outcome.APPLIED)]
    assert (
        ticket.entries.filter(
            author_id=system_account_id(), kind=EntryKind.NOTE, body="Review the reply"
        ).count()
        == 2
    )


def test_reply_meets_first_response_when_a_rule_starts_a_clock(agent, admin, pickup_category):
    ServiceTarget.objects.create(name="Fast", priority="high", first_response_minutes=10)
    ticket = new_request(agent, pickup_category, channel="email")
    rule(admin, Event.STATUS, priority="high")
    entry = services.add_entry(
        actor=agent,
        request=ticket,
        expected_revision=1,
        kind=EntryKind.REPLY,
        body="Please confirm a time.",
        new_status=Status.WAITING_CLIENT,
    )
    ticket.refresh_from_db()
    assert ticket.clock.first_response_met_at == entry.created_at


def test_client_reply_queues_notices_only_for_a_current_assignee(
    agent, admin, portal_user, pickup_category
):
    ticket = new_request(portal_user, pickup_category)
    TeamMembership.objects.create(team=ticket.team, user=agent)
    services.take(actor=agent, request=ticket, expected_revision=1)
    rule(admin, Event.CLIENT_REPLY, team=Team.objects.create(name="Review", slug="review"))
    services.add_entry(
        actor=portal_user,
        request=ticket,
        expected_revision=2,
        kind=EntryKind.REPLY,
        body="New information.",
    )
    ticket.refresh_from_db()
    assert ticket.assignee_id is None
    assert not Notice.objects.filter(
        object_id=ticket.pk, recipient=agent, events=["client_reply"]
    ).exists()


@pytest.mark.parametrize("release", ["remove", "deactivate"])
def test_taking_work_and_returning_it_to_the_queue(agent, admin, pickup_category, release):
    ticket = new_request(agent, pickup_category)
    membership = TeamMembership.objects.create(team=ticket.team, user=agent)
    rule(admin, Event.ASSIGNED, equals("to.assignee", agent.pk), note="Taken")
    rule(
        admin,
        Event.ASSIGNED,
        equals("from.assignee", agent.pk),
        {"field": "to.assignee", "op": "empty", "value": ""},
        priority="high",
    )
    services.take(actor=agent, request=ticket, expected_revision=1)
    assert runs(ticket) == [(Event.ASSIGNED, Outcome.APPLIED), (Event.ASSIGNED, Outcome.UNMATCHED)]
    if release == "remove":
        assert remove_member(actor=admin, membership=membership) == 1
    else:
        agent.is_active = False
        agent.save(update_fields=["is_active"])
    ticket.refresh_from_db()
    assert (ticket.revision, ticket.assignee, ticket.priority) == (3, None, "high")
    assert runs(ticket)[2:] == [
        (Event.ASSIGNED, Outcome.UNMATCHED),
        (Event.ASSIGNED, Outcome.APPLIED),
    ]


@pytest.mark.django_db(transaction=True)
def test_account_change_keeps_input_when_a_release_rule_is_busy(
    client, agent, admin, pickup_category
):
    team = Team.objects.create(name="Review", slug="review")
    TeamMembership.objects.create(team=pickup_category.default_team, user=agent)
    ticket = new_request(agent, pickup_category, assignee=agent)
    rule(admin, Event.ASSIGNED, team=team)
    client.force_login(make_owner())
    url = change_url(agent)
    form = client.get(url).context["adminform"].form
    posted = page_data(form, is_active="", first_name="Example", confirm_password=PASSWORD)
    other = connections.create_connection("default")
    try:
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute("SELECT id FROM teams_team WHERE id = %s FOR NO KEY UPDATE", [team.pk])
        page = client.post(url, posted)
    finally:
        other.close()

    assert page.status_code == 200
    form = page.context["adminform"].form
    assert "routing team is busy" in str(form.non_field_errors())
    assert form["first_name"].value() == "Example"
    agent.refresh_from_db()
    ticket.refresh_from_db()
    assert agent.is_active and ticket.assignee == agent and ticket.revision == 1
    assert not Deactivation.objects.filter(user=agent).exists()
    assert not runs(ticket)
    assert client.post(url, posted).status_code == 302
    ticket.refresh_from_db()
    assert ticket.team == team and ticket.assignee_id is None
    assert Deactivation.objects.get(user=agent).tickets_returned == 1
    assert runs(ticket) == [(Event.ASSIGNED, Outcome.APPLIED)]


def test_bulk_changes_skip_unchanged_rows_and_share_one_publication(agent, admin, pickup_category):
    a, b, c = (new_request(agent, pickup_category) for _ in range(3))
    other = Team.objects.create(name="Deliveries", slug="deliveries")
    rule(admin, Event.ASSIGNED, equals("to.team", other.pk), priority="high")
    services.assign(actor=agent, request=a, expected_revision=1, team=other)
    assert runs(a) == [(Event.ASSIGNED, Outcome.APPLIED)]
    with CaptureQueriesContext(connection) as queries:
        count = services.bulk_assign(actor=agent, selected=selection([a, b, c]), team=other)
    assert count == 2
    statements = [q["sql"] for q in queries]
    (team_lock,) = [
        i for i, sql in enumerate(statements) if 'FROM "teams_team"' in sql and " FOR " in sql
    ]
    (read_rules,) = [i for i, sql in enumerate(statements) if 'FROM "routing_rule"' in sql]
    assert team_lock < read_rules
    assert runs(a) == runs(b) == runs(c) == [(Event.ASSIGNED, Outcome.APPLIED)]

    services.change_status(
        actor=agent, request=b, expected_revision=2, status=Status.WAITING_CLIENT
    )
    with CaptureQueriesContext(connection) as queries:
        count = services.bulk_status(
            actor=agent, selected=selection([a, b, c]), status=Status.WAITING_CLIENT
        )
    assert count == 2
    assert sum('FROM "routing_rule"' in q["sql"] for q in queries) == 1
    rule(admin, Event.STATUS, equals("from.status", Status.WAITING_CLIENT), note="Back in queue")
    assert services.bulk_status(actor=agent, selected=selection([a, b]), status=Status.OPEN) == 2
    assert runs(a)[1:] == runs(b)[1:] == [(Event.STATUS, Outcome.APPLIED)]
    assert len(runs(c)) == 1


@pytest.mark.parametrize("how", ["manual", "bulk", "scheduled"])
def test_no_rule_action_on_closing(agent, admin, pickup_category, how):
    ticket = services.change_status(
        actor=agent,
        request=new_request(agent, pickup_category),
        expected_revision=1,
        status=Status.RESOLVED,
        summary="Delivered",
    )
    rule(admin, Event.STATUS, note="Review", priority="high")
    if how == "manual":
        services.change_status(
            actor=agent, request=ticket, expected_revision=2, status=Status.CLOSED
        )
    elif how == "bulk":
        assert services.bulk_close(actor=agent, selected=selection([ticket])) == 1
    else:
        JobSettings.objects.update_or_create(pk=1, defaults={"close_resolved_after_days": 1})
        assert close_resolved_tickets(now=ticket.resolved_at + timedelta(days=2))["closed"] == 1
    ticket.refresh_from_db()
    assert (ticket.status, ticket.priority, ticket.revision) == (Status.CLOSED, "normal", 3)
    assert runs(ticket) == [(Event.STATUS, Outcome.CLOSED)]
    assert not ticket.entries.filter(body="Review").exists()


def test_stale_and_out_of_scope_changes_cannot_start_rules(
    agent, admin, portal_user, pickup_category
):
    ticket = new_request(agent, pickup_category)
    rule(admin, Event.CLIENT_REPLY, note="Reply")
    rule(admin, Event.STATUS, priority="high")
    with pytest.raises(ServiceRequest.DoesNotExist):
        services.add_entry(
            actor=portal_user,
            request=ticket,
            kind=EntryKind.REPLY,
            body="Comment",
            expected_revision=1,
        )
    with pytest.raises(ValidationError, match="Reload"):
        services.change_status(
            actor=agent, request=ticket, expected_revision=0, status=Status.WAITING_CLIENT
        )
    assert not runs(ticket)


def test_failed_rule_history_rolls_back_whole_batch(agent, admin, pickup_category, monkeypatch):
    first, second = (new_request(agent, pickup_category) for _ in range(2))
    rule(admin, Event.STATUS, priority="high", note="Confirm pickup")
    save = RuleRun.objects.bulk_create

    def fail_second(rows):
        if rows[0].request_id == second.pk:
            raise RuntimeError("Could not record the run")
        return save(rows)

    monkeypatch.setattr(RuleRun.objects, "bulk_create", fail_second)
    with pytest.raises(RuntimeError, match="Could not record"):
        services.bulk_status(
            actor=agent, selected=selection([first, second]), status=Status.WAITING_CLIENT
        )
    for ticket in first, second:
        ticket.refresh_from_db()
        assert (ticket.status, ticket.priority, ticket.revision) == (Status.OPEN, "normal", 1)
        assert not ticket.entries.filter(body="Confirm pickup").exists()
        assert not runs(ticket)
    assert not AuditEvent.objects.filter(
        action__in=["request.status_changed", "request.rule_applied"]
    ).exists()


def test_correction_uses_both_answer_versions_and_skips_no_change(agent, admin, pickup):
    ticket = staff_raise(agent, pickup, {"count": 2})
    before = current(ticket)["count"]
    rule(
        admin,
        Event.ANSWER,
        equals(f"from.answer.{before.field_id}", 2),
        equals(f"to.answer.{before.field_id}", 4),
        priority="high",
    )

    def correct(count):
        forms.correct_values(
            actor=agent,
            request=ticket,
            expected_definition=definition_of(ticket),
            values={"count": count},
            reason="Recounted",
            expected={"count": before.pk},
        )

    with pytest.raises(ValidationError, match="Nothing changed"):
        correct(2)
    correct(4)
    with pytest.raises(ValidationError):
        correct(5)  # stale value id
    ticket.refresh_from_db()
    assert (ticket.revision, ticket.priority) == (2, "high")
    assert runs(ticket) == [(Event.ANSWER, Outcome.APPLIED)]


def test_patient_correction_is_an_event_but_neither_value_is_available(
    agent, admin, capable, pickup
):
    ticket = staff_raise(agent, pickup, {"count": 2})
    before = current(ticket)["count"]
    rule(admin, Event.ANSWER, equals(f"from.answer.{before.field_id}", 2), priority="high")
    rule(admin, Event.ANSWER, equals(f"answer.{before.field_id}", 4), priority="urgent")
    rule(admin, Event.ANSWER, note="Review the correction")
    forms.update_field(
        actor=admin,
        field_id=before.field_id,
        expected_revision=1,
        reason="Protect this field",
        holds_patient_information=True,
    )

    def correct(user):
        forms.correct_values(
            actor=user,
            request=ticket,
            expected_definition=definition_of(ticket),
            values={"count": 4},
            reason="",
            reason_code=PatientReason.TYPING,
            expected={"count": before.pk},
        )

    with pytest.raises(PermissionDenied):
        correct(agent)
    assert not runs(ticket)
    correct(capable)
    assert runs(ticket) == [
        (Event.ANSWER, Outcome.UNMATCHED),
        (Event.ANSWER, Outcome.UNMATCHED),
        (Event.ANSWER, Outcome.APPLIED),
    ]


@pytest.mark.parametrize("action", ["take", "entry", "correct"])
def test_restricted_transfer_returns_to_queue_after_a_successful_save(
    client, agent, admin, pickup, action
):
    pickup.category.is_restricted = True
    pickup.category.save(update_fields=["is_restricted"])
    ticket = staff_raise(agent, pickup, {"count": 2})
    TeamMembership.objects.create(team=ticket.team, user=agent)
    destination = Team.objects.create(name="Review", slug="review")
    event = {"take": Event.ASSIGNED, "entry": Event.STATUS, "correct": Event.ANSWER}[action]
    rule(admin, event, team=destination)

    client.force_login(agent)
    if action == "correct":
        url = reverse("request_details:edit", args=[ticket.number])
        data = {
            "field-count": "4",
            "seen_count": current(ticket)["count"].pk,
            "reason": "Recounted",
            "form_definition": definition_of(ticket),
        }
    else:
        url = reverse(f"desk:request-{action}", args=[ticket.pk])
        data = {"expected_revision": ticket.revision, "list": "q=pickup&order=number"}
        if action == "entry":
            data.update(
                kind=EntryKind.NOTE, body="Awaiting a call", new_status=Status.WAITING_CLIENT
            )
    response = client.post(url, data)
    ticket.refresh_from_db()
    assert ticket.team == destination and ticket.assignee_id is None
    assert ticket.revision == 2 and runs(ticket) == [(event, Outcome.APPLIED)]
    queue = reverse("desk:request-list")
    assert response.url == (queue if action == "correct" else f"{queue}?q=pickup")
    messages = [str(m) for m in get_messages(response.wsgi_request)]
    assert "Assigned to you." not in messages
    assert any("outside what you can see" in message for message in messages)
    assert client.get(reverse("desk:request-detail", args=[ticket.pk])).status_code == 404


def test_take_reports_automatic_transfer_when_ticket_remains_visible(
    client, admin, agent, pickup_category
):
    ticket = new_request(agent, pickup_category)
    TeamMembership.objects.create(team=ticket.team, user=agent)
    rule(admin, Event.ASSIGNED, team=Team.objects.create(name="Review", slug="review"))
    client.force_login(agent)
    response = client.post(
        reverse("desk:request-take", args=[ticket.pk]), {"expected_revision": ticket.revision}
    )
    assert response.url == reverse("desk:request-detail", args=[ticket.pk])
    messages = [str(m) for m in get_messages(response.wsgi_request)]
    assert "Assigned to you." not in messages
    assert any("moved" in message for message in messages)


@pytest.mark.parametrize(
    "new_priority,event", [("urgent", Event.PRIORITY), ("high", Event.CATEGORY)]
)
def test_one_action_set_for_overlapping_trigger_events(
    agent, admin, pickup_category, new_priority, event
):
    ticket = new_request(agent, pickup_category)
    other = RequestCategory.objects.create(
        key="return", name="Return", parent=pickup_category.parent
    )
    team = Team.objects.create(name="Returns", slug="returns")
    TeamMembership.objects.create(team=team, user=agent, is_lead=True)
    rule(
        admin,
        Event.PRIORITY,
        triggers=[
            {"event": "priority", "condition": equals("to.priority", "urgent")},
            {"event": "category", "condition": equals("to.category", other.pk)},
        ],
        note="Review the returned item.",
        team=team,
        notify=["leads"],
        stop=True,
    )
    rule(admin, Event.CATEGORY, note="Skipped")
    ticket = services.update_properties(
        actor=agent,
        request=ticket,
        expected_revision=1,
        category=other,
        priority=new_priority,
    )
    run = ticket.rule_runs.get()
    assert (run.event, run.team, run.noted, run.notified) == (event, team, True, 1)
    assert ticket.entries.filter(body="Review the returned item.").count() == 1
    assert ticket.entries.get(event_action="rule_applied").event_data["trigger"] == event
    assert Notice.objects.filter(topic="routing.rule", object_id=ticket.pk).count() == 1


def test_answer_trigger_preserves_answer_type_and_excludes_patient_fields(agent, admin, pickup):
    ticket = staff_raise(agent, pickup, {"count": 2})
    before = current(ticket)["count"]
    rows = [
        {"event": "client_reply"},
        {"event": "answer", "condition": equals(f"to.answer.{before.field_id}", 4)},
    ]
    definition = rule(admin, Event.CLIENT_REPLY, triggers=rows, priority="high")
    assert definition.current.triggers[1]["condition"]["kind"] == before.kind
    forms.correct_values(
        actor=agent,
        request=ticket,
        expected_definition=definition_of(ticket),
        values={"count": 4},
        reason="Recounted",
        expected={"count": before.pk},
    )
    assert runs(ticket) == [(Event.ANSWER, Outcome.APPLIED)]
    forms.update_field(
        actor=admin,
        field_id=before.field_id,
        expected_revision=1,
        reason="Protect this field",
        holds_patient_information=True,
    )
    with pytest.raises(ValidationError):
        rule(admin, Event.CLIENT_REPLY, triggers=rows, priority="urgent")
