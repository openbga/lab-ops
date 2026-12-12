"""Administrative presets add a dormant workflow only when creating a new tracking form."""

import pytest
from django.core.exceptions import ValidationError

from approvals import workflow
from approvals.models import Outcome, State
from approvals.setup import save_step
from core.models import AuditEvent
from desk import services as desk
from desk.models import Status
from request_forms import definition
from request_forms.models import RequestTemplate
from request_forms.presets import FORM_PRESETS, load_form_presets
from request_forms.services import create_request_with_form
from taxonomy.services import load_presets
from ticket_tasks import services as tasks
from ticket_tasks.models import Outcome as TaskOutcome

pytestmark = pytest.mark.django_db


def test_admin_can_reload_tracking_forms_without_changing_local_setup(admin):
    load_presets(actor=admin, keys=["clinical", "environmental", "food-manufacturing"])
    specs = {
        spec.key: spec
        for preset in FORM_PRESETS.values()
        for spec in preset.templates
        if spec.approval_steps
    }
    forms = RequestTemplate.objects.filter(key__in=specs).select_related("category")
    assert forms.count() == 12
    for template in forms:
        spec = specs[template.key]
        assert template.category.key == spec.category
        assert template.offered_in_portal == spec.offered_in_portal
        assert template.fields.get(key="request-reference").copy_on_repeat is False
        steps = list(template.approval_steps.all())
        assert [step.name for step in steps] == [step.name for step in spec.approval_steps]
        assert [step.position for step in steps] == list(range(1, len(steps) + 1))
        for step in steps:
            assert step.preset and step.active
            assert not step.people.exists()
            assert all(
                value is None
                for value in (
                    step.team_id,
                    step.table_id,
                    step.target_hours,
                    step.calendar_id,
                    step.reminder_hours,
                )
            )
            assert step.conditions == {}
        recipe = template.task_recipes.get()
        assert recipe.active and recipe.after_approval
        assert recipe.team_id is None and recipe.assignee_id is None

    report = forms.get(key="report-amendment-status")
    known_definition = definition.token(report)
    first_step = report.approval_steps.first()
    save_step(
        actor=admin,
        template_id=report.pk,
        expected_revision=report.revision,
        step_id=first_step.pk,
        name="Office review",
        instructions=first_step.instructions,
        position=first_step.position,
        people=[admin],
        reason="Choose a reviewer for report requests.",
    )
    report.refresh_from_db()
    assert not definition.unchanged(report, known_definition)
    known_definition = definition.token(report)
    recipe = report.task_recipes.get()
    tasks.save_recipe(
        actor=admin,
        template_id=report.pk,
        expected_revision=report.revision,
        recipe_id=recipe.pk,
        title="Record the office review",
        after_approval=True,
        active=False,
        reason="Keep this as a starting point for later.",
    )
    report.refresh_from_db()
    assert not definition.unchanged(report, known_definition)
    known_definition = definition.token(report)
    events = AuditEvent.objects.count()
    counts = load_form_presets(
        actor=admin, keys=["clinical", "environmental", "food-manufacturing"]
    )

    assert not any(counts.values())
    assert definition.unchanged(report, known_definition)
    assert AuditEvent.objects.count() == events
    first_step.refresh_from_db()
    assert first_step.name == "Office review"
    assert list(first_step.people.all()) == [admin]
    recipe.refresh_from_db()
    assert recipe.title == "Record the office review" and not recipe.active


def test_loading_presets_leaves_existing_tracking_key_and_legacy_form_alone(admin, pickup_category):
    local = RequestTemplate.objects.create(
        key="report-amendment-status", name="Local status check", category=pickup_category
    )
    legacy = RequestTemplate.objects.create(
        key="add-on", name="Local order change", category=pickup_category
    )
    ticket = create_request_with_form(
        actor=admin,
        template=legacy,
        expected_definition=definition.token(legacy),
        values={},
        channel="phone",
        first_entry_kind="note",
    )
    revision = ticket.revision
    load_presets(actor=admin, keys=[])
    ticket.refresh_from_db()
    assert ticket.revision == revision
    assert not ticket.approval_states.exists() and not ticket.tasks.exists()
    assert _resolve(admin, ticket).status == Status.RESOLVED

    local.refresh_from_db()
    legacy.refresh_from_db()
    assert local.category == pickup_category and local.name == "Local status check"
    assert local.revision == 1 and not local.fields.exists()
    assert legacy.category == pickup_category and legacy.name == "Local order change"
    for template in (local, legacy):
        assert not template.approval_steps.exists()
        assert not template.task_recipes.exists()
    assert RequestTemplate.objects.filter(key="add-on-request-status").exists()


def _raise(actor, form):
    return create_request_with_form(
        actor=actor,
        template=form,
        expected_definition=definition.token(form),
        values={"request-reference": "RPT-TEST-42", "update-needed": "Confirm the current status."},
        channel="portal" if actor.client_id else "phone",
        first_entry_kind="reply",
    )


def _resolve(actor, ticket):
    return desk.change_status(
        actor=actor,
        request=ticket,
        expected_revision=ticket.revision,
        status=Status.RESOLVED,
        summary="Status recorded.",
    )


def test_new_preset_tickets_wait_only_after_approvers_are_chosen(admin, portal_user):
    load_presets(actor=admin, keys=[])
    report = RequestTemplate.objects.get(key="report-amendment-status")
    before = _raise(portal_user, report)
    assert not before.approval_states.exists() and not before.tasks.exists()
    assert _resolve(admin, before).status == Status.RESOLVED

    for step in report.approval_steps.all():
        save_step(
            actor=admin,
            template_id=report.pk,
            step_id=step.pk,
            expected_revision=report.revision,
            name=step.name,
            instructions=step.instructions,
            position=step.position,
            people=[admin],
            reason="Choose a reviewer for report requests.",
        )
        report.refresh_from_db()

    ticket = _raise(portal_user, report)
    assert not before.approval_states.exists() and not before.tasks.exists()
    assert not ticket.tasks.exists()
    with pytest.raises(ValidationError, match="A decision is still needed"):
        _resolve(admin, ticket)
    for key in ("request-review", "records-review"):
        waiting = ticket.approval_states.get(state=State.WAITING)
        assert waiting.slot.key == key
        assert not ticket.tasks.exists()
        ticket = workflow.decide(
            actor=admin,
            ticket=ticket,
            expected_revision=ticket.revision,
            attempt_id=waiting.attempt_id,
            outcome=Outcome.APPROVED,
        )
    task = ticket.tasks.get()
    assert task.title == "Record the outcome"
    assert task.team_id == ticket.team_id and task.assignee_id is None and task.due_date is None
    with pytest.raises(ValidationError, match="Finish or cancel all tasks"):
        _resolve(admin, ticket)
    tasks.finish(
        actor=admin,
        ticket=ticket,
        task_id=task.pk,
        expected_revision=ticket.revision,
        outcome=TaskOutcome.DONE,
        result="Recorded the status on the ticket.",
    )
    ticket.refresh_from_db()
    assert _resolve(admin, ticket).status == Status.RESOLVED
