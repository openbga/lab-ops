from datetime import UTC, date, datetime

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction

from core.models import AuditEvent
from desk import services as desk
from desk.models import ServiceRequest, Status
from desk.tests.test_contract import new_request
from desk.tests.test_review_assignment_lock_order_verify3 import Held, Session
from locations.models import PerformingLaboratory
from region_access.models import RegionPolicy
from request_forms import definition
from request_forms.services import create_request_with_form
from ticket_tasks import selectors, services
from ticket_tasks.models import Plan, Task

pytestmark = pytest.mark.django_db


def add(ticket, actor, team, **kwargs):
    return services.add(
        ticket=ticket,
        actor=actor,
        title="Confirm mailing address",
        team=team,
        expected_revision=ticket.revision,
        **kwargs,
    )


def resolve(ticket, actor):
    return desk.change_status(
        request=ticket,
        actor=actor,
        status=Status.RESOLVED,
        expected_revision=ticket.revision,
        summary="Address confirmed.",
    )


def finish(task, actor, **kwargs):
    return services.finish(
        ticket=task.ticket,
        actor=actor,
        task_id=task.pk,
        expected_revision=task.ticket.revision,
        **kwargs,
    )


def test_add_permissions_owner_and_immutable_record(
    ticket, admin, agent, quality, join, clinic_portal
):
    for other in (agent, clinic_portal):
        with pytest.raises(PermissionDenied):
            add(ticket, other, quality)
        with pytest.raises(ValidationError):
            add(ticket, admin, quality, assignee=other)
    join(agent, ticket.team)
    task = add(ticket, agent, quality, note="Private instructions")
    assert task.created_by == agent
    assert task.ticket.revision == ticket.revision + 1
    with pytest.raises(ValidationError, match="changed"):
        add(ticket, admin, quality)
    with pytest.raises(ValidationError, match="tasks"):
        services.ensure_resolvable(ticket)
    qs = Task.objects.filter(pk=task.pk)
    for mutation in (qs.delete, lambda: qs.update(note="Overwritten")):
        with pytest.raises(DatabaseError, match="finished once"), transaction.atomic():
            mutation()
    event = AuditEvent.objects.get(action="request.task_added")
    assert event.actor == agent and event.after == {"task_id": task.pk}


def test_restricted_tasks_stay_on_ticket_team(privacy_category, admin, agent, quality, join):
    private = new_request(admin, privacy_category)
    with pytest.raises(ServiceRequest.DoesNotExist):
        add(private, agent, quality)
    from teams.models import ensure_default_team

    other = ensure_default_team()
    join(agent, other)
    with pytest.raises(ValidationError, match="restricted"):
        add(private, admin, other, assignee=agent)
    assert not Task.objects.exists()
    join(agent, quality)
    assert add(private, agent, quality).team == quality


def test_recipe_revision_reason_and_admin_only(template, admin, agent):
    args = dict(title="Check address", key="address", template_id=template.pk, expected_revision=1)
    token = definition.token(template)
    with pytest.raises(PermissionDenied):
        services.save_recipe(actor=agent, **args)
    recipe = services.save_recipe(actor=admin, **args)
    assert token != definition.token(template)
    with pytest.raises(ValidationError, match="changed"):
        services.save_recipe(actor=admin, **args)
    args.update(expected_revision=2, recipe_id=recipe.pk, active=False)
    with pytest.raises(ValidationError, match="why"):
        services.save_recipe(actor=admin, **args)
    edited = services.save_recipe(actor=admin, reason="Retired", **args)
    assert edited.revision == 2 and not edited.active
    assert AuditEvent.objects.get(action="task_recipe.changed").reason == "Retired"


def test_history_plan_matches_ticket_and_is_immutable(ticket, template, admin):
    recipe = services.save_recipe(
        actor=admin,
        template_id=template.pk,
        title="Check address",
        key="address",
        expected_revision=1,
    )
    plan = Plan.objects.create(ticket=ticket, recipe=recipe, title=recipe.title, key=recipe.key)
    with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
        Plan.objects.filter(pk=plan.pk).update(title="Changed")
    with pytest.raises(DatabaseError, match="match"), transaction.atomic():
        Task.objects.create(
            ticket=ticket, plan=plan, team=ticket.team, created_by=admin, title="Other"
        )


@pytest.mark.django_db(transaction=True)
def test_resolve_waits_for_new_task(admin, ticket, quality):
    held = Held(lambda: add(ticket, admin, quality))
    try:
        competing = Session(lambda: resolve(ticket, admin)).start()
        assert competing.waiting_or_ended() == "waiting"
    finally:
        assert held.release() == "done"
    assert competing.join() == "refused"
    ticket.refresh_from_db()
    assert ticket.status == Status.OPEN and ticket.tasks.count() == 1


@pytest.mark.parametrize("outcome", ["done", "cancelled"])
def test_finish_once_and_resolve(ticket, admin, agent, quality, join, make_user, outcome):
    join(agent, quality)
    task = add(ticket, admin, quality, assignee=agent)
    ticket.refresh_from_db()
    with pytest.raises(ValidationError, match="tasks"):
        resolve(ticket, admin)
    with pytest.raises(PermissionDenied):
        finish(task, make_user("other", "technical"), outcome=outcome, result="Checked")
    with pytest.raises(ValidationError, match="why"):
        finish(task, agent, outcome=outcome, result="  ")
    ended = finish(task, agent, outcome=outcome, result="Private result")
    assert ended.finished_by == agent and ended.finished_at
    with pytest.raises(ValidationError, match="already"):
        finish(ended, admin, outcome=outcome, result="Again")
    with pytest.raises(DatabaseError, match="finished once"), transaction.atomic():
        Task.objects.filter(pk=task.pk).update(result="Changed later")
    assert AuditEvent.objects.get(action=f"request.task_{outcome}").after == {"task_id": task.pk}
    resolve(ended.ticket, admin)
    ticket.refresh_from_db()
    with pytest.raises(ValidationError, match="Reopen"):
        add(ticket, admin, quality)


def test_temporary_scope_for_exact_work_only(ticket, admin, agent, quality, join, make_user):
    from approvals.selectors import work_tickets
    from desk.selectors import staff_requests

    other = make_user("elsewhere", "supervisor")
    quality.laboratory = PerformingLaboratory.objects.create(code="FAR", name="Elsewhere")
    quality.save()
    join(agent, quality)
    member = join(other, quality)
    named = add(ticket, admin, quality, assignee=agent)
    RegionPolicy.objects.create(is_enabled=True)
    assert not staff_requests(agent).exists()
    assert list(work_tickets(agent)) == [ticket]
    assert not work_tickets(other).exists()
    with pytest.raises(ServiceRequest.DoesNotExist):
        add(named.ticket, agent, quality)
    join(admin, ticket.team)
    shared = add(named.ticket, admin, quality)
    assert list(selectors.for_team(other, quality)) == [shared]
    named.ticket.refresh_from_db()
    with pytest.raises(Task.DoesNotExist):
        finish(named, other, outcome="done", result="Attempt on a colleague's task")
    member.delete()
    with pytest.raises(ServiceRequest.DoesNotExist):
        finish(shared, other, outcome="done", result="No longer a member")
    ended = finish(shared, agent, outcome="done", result="Checked")
    named.ticket = ended.ticket
    finish(named, agent, outcome="done", result="Confirmed")
    assert not work_tickets(agent).exists()


def test_day_at_ticket_lab_and_overdue_first(ticket, quality, agent, admin, join):
    join(agent, quality)
    west = PerformingLaboratory.objects.create(
        code="WEST", name="Western", timezone="America/Los_Angeles"
    )
    ticket.laboratory = west
    ticket.save(update_fields=["laboratory"])
    no_date = add(ticket, admin, quality, assignee=agent)
    due = add(no_date.ticket, admin, quality, due_date=date(2026, 12, 11), assignee=agent)
    late = add(due.ticket, admin, quality, due_date=date(2026, 12, 10), assignee=agent)
    before = datetime(2026, 12, 12, 7, 59, tzinfo=UTC)
    after = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)
    for tasks in (
        selectors.mine(agent, now=before),
        selectors.for_team(admin, quality, now=before),
    ):
        assert list(tasks) == [late, due, no_date]
        assert [t.is_overdue for t in tasks] == [True, False, False]
        assert list(selectors.overdue(tasks, now=before)) == [late]
        assert list(selectors.overdue(tasks, now=after)) == [late, due]


@pytest.mark.parametrize("portal", [False, True])
def test_intake_plan_survives_changes_and_appeals(template, admin, clinic_portal, portal):
    common = dict(template_id=template.pk, actor=admin)
    old = definition.token(template)
    services.save_recipe(**common, title="Call office", key="call", expected_revision=1)
    delayed = services.save_recipe(
        **common, title="Confirm address", key="check", expected_revision=2, after_approval=True
    )
    intake = dict(
        actor=clinic_portal if portal else admin,
        template=template,
        values={},
        channel="portal" if portal else "phone",
        first_entry_kind="reply",
    )
    with pytest.raises(ValidationError):
        create_request_with_form(**intake, expected_definition=old)
    ticket = create_request_with_form(**intake, expected_definition=definition.token(template))
    assert ticket.tasks.get().title == "Call office"
    assert ticket.task_plans.count() == 2
    services.save_recipe(
        **common,
        recipe_id=delayed.pk,
        title="Replacement",
        expected_revision=3,
        reason="Updated instructions",
        active=False,
    )
    with transaction.atomic():
        services.approved(ticket, admin)
        services.approved(ticket, admin)
    assert ticket.tasks.count() == 2
    assert ticket.tasks.get(plan__after_approval=True).title == "Confirm address"


@pytest.mark.django_db(transaction=True)
def test_competing_finishes_write_one_outcome(ticket, admin, quality):
    task = add(ticket, admin, quality)
    held = Held(lambda: finish(task, admin, outcome="done", result="Confirmed"))
    try:
        other = Session(
            lambda: finish(task, admin, outcome="cancelled", result="Duplicate")
        ).start()
        assert other.waiting_or_ended() == "waiting"
    finally:
        assert held.release() == "done"
    assert other.join() == "refused"
    task.refresh_from_db()
    assert task.outcome == "done"
    assert not AuditEvent.objects.filter(action="request.task_cancelled").exists()


@pytest.mark.parametrize("withdraw", ["done", "cancelled", "removed", "restricted", "deactivated"])
def test_assignment_notice_only_while_current(ticket, admin, agent, quality, join, withdraw):
    from jobs.models import Notice
    from ticket_tasks import hooks

    member = join(agent, quality)
    task = add(ticket, admin, quality, assignee=agent, note="Private mailing instructions")
    notice = Notice.objects.get(topic=hooks.TOPIC)
    assert notice.recipient == agent and notice.data == {"task": task.pk}
    sent = hooks.prepare(notice)
    assert sent.to == agent.email and ticket.number in sent.subject + sent.body
    for text in (task.note, task.title, ticket.subject):
        assert text not in sent.subject + sent.body
    if withdraw == "removed":
        member.delete()
    elif withdraw == "restricted":
        ticket.category.is_restricted = True
        ticket.category.save()
    elif withdraw == "deactivated":
        agent.is_active = False
        agent.save()
    else:
        finish(task, agent, outcome=withdraw, result="Recorded")
    assert hooks.prepare(notice) is None


def test_notice_failure_undoes_add_and_revision(ticket, admin, agent, quality, join, monkeypatch):
    from ticket_tasks import hooks

    def fail(*args):
        raise RuntimeError("Could not enqueue")

    join(agent, quality)
    monkeypatch.setattr(hooks, "assigned", fail)
    with pytest.raises(RuntimeError, match="enqueue"):
        add(ticket, admin, quality, assignee=agent)
    ticket.refresh_from_db()
    assert ticket.revision == 1 and not ticket.tasks.exists()
    assert not AuditEvent.objects.filter(action="request.task_added").exists()


def test_stale_form_assignment_falls_back_to_ticket_team(admin, agent, quality, join, template):
    from jobs.models import Notice
    from ticket_tasks import hooks

    member = join(agent, quality)
    services.save_recipe(
        actor=admin,
        template_id=template.pk,
        title="Inform billing",
        key="billing",
        team=quality,
        assignee=agent,
        after_approval=True,
        expected_revision=1,
    )
    ticket = create_request_with_form(
        actor=admin,
        template=template,
        expected_definition=definition.token(template),
        values={},
        channel="phone",
        first_entry_kind="note",
    )
    assert not ticket.tasks.exists()
    member.delete()
    services.approved(ticket, admin)
    task = ticket.tasks.get()
    assert task.team == ticket.team and not task.assignee
    assert task.plan.team == quality and task.plan.assignee == agent
    assert not Notice.objects.filter(topic=hooks.TOPIC).exists()


def test_task_notice_crosses_teams_only_within_location(ticket, admin, agent, quality, join):
    from jobs.models import Notice
    from teams.models import TeamPolicy
    from ticket_tasks import hooks

    quality.laboratory = PerformingLaboratory.objects.create(code="FAR", name="Elsewhere")
    quality.save()
    join(agent, quality)
    TeamPolicy.objects.create(is_enabled=True)
    add(ticket, admin, quality, assignee=agent)
    notice = Notice.objects.get(topic=hooks.TOPIC)
    assert hooks.prepare(notice).to == agent.email
    RegionPolicy.objects.create(is_enabled=True)
    assert hooks.prepare(notice) is None
    join(agent, ticket.team)
    assert hooks.prepare(notice).to == agent.email
