"""Publish a form's approval plan without revisiting existing tickets."""

import json

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.forms.models import model_to_dict
from django.utils import timezone

from accounts.acting import hold_actor
from core.audit import record_event
from decision_tables.approvers import available_tables, validate_recipients, validate_table
from locations.models import hold_locations
from request_forms import definition
from request_forms.models import RequestTemplate
from request_forms.services import STALE, require_setup
from routing.conditions import directory_conditions_available, load_catalog, validate_conditions
from routing.locks import hold_rules
from service_levels.models import BusinessCalendar

from .deadlines import due_at
from .eligibility import amount_fields
from .models import Step

MAX_HOURS = 8760
MAX_STEPS = 3
EVERY_TICKET = {"all": []}


def catalog_for(actor, template):
    """Only structured answers belonging to this form can appear in a comparison or trial."""
    require_setup(actor)
    answers = {f"answer.{pk}" for pk in template.fields.values_list("pk", flat=True)}
    return {
        key: field
        for key, field in load_catalog(actor=actor).items()
        if not key.startswith("answer.") or key in answers
    }


def may_edit(actor, step):
    require_setup(actor)
    return directory_conditions_available(actor, step.conditions or EVERY_TICKET) and (
        not step.table_id
        or available_tables(actor, step.template)
        .filter(pk=step.table_id, current_version_id=step.table.current_version_id)
        .exists()
    )


def _state(step, people):
    return {**model_to_dict(step, exclude=["people"]), "people": sorted(people)}


def _timing(target_hours, calendar, reminder_hours):
    for name, value in (("target_hours", target_hours), ("reminder_hours", reminder_hours)):
        if value is not None and (type(value) is not int or not 1 <= value <= MAX_HOURS):
            raise ValidationError({name: f"Enter a whole number from 1 to {MAX_HOURS}."})
    if calendar is not None:
        if not target_hours:
            raise ValidationError({"target_hours": "Enter a target or clear the calendar."})
        calendar = (
            BusinessCalendar.objects.select_for_update(no_key=True)
            .filter(pk=calendar.pk, is_active=True)
            .first()
        )
        if not calendar:
            raise ValidationError({"calendar": "Choose an active calendar."})
        due_at(timezone.now(), target_hours, calendar)
    return calendar


def _recipients(actor, template, step, people, team, table):
    if table:
        if people or team:
            raise ValidationError({"table": "Choose a table or name staff and a team directly."})
        return validate_table(actor=actor, template=template, table=table)
    if not people and not team:
        if not step.preset:
            raise ValidationError("Choose the client organization, staff, a team or a table.")
        return None
    validate_recipients(template, people, team and team.pk)
    return None


def _client_source(step, *, people, team, table, amount_field, margin):
    if not step.client_approval:
        if amount_field is not None or margin is not None:
            raise ValidationError({"client_approval": "Select client approval to use an amount."})
        return None, None
    if people or team or table:
        raise ValidationError(
            {"client_approval": "Clear the named staff, team and approval table."}
        )
    if step.active and step.template.category.preset == "privacy":
        raise ValidationError({"client_approval": "Privacy tickets cannot use client approval."})
    if (
        amount_field is not None
        and not amount_fields(step.template_id).filter(pk=amount_field.pk).exists()
    ):
        raise ValidationError({"amount_field": "Choose an active number field visible to clients."})
    if margin is not None:
        if amount_field is None:
            raise ValidationError({"margin": "Choose an amount field or clear the margin."})
        try:
            margin = Step._meta.get_field("margin").clean(margin, step)
        except ValidationError as exc:
            raise ValidationError({"margin": exc.messages}) from exc
        if margin < 0:
            raise ValidationError({"margin": "Enter zero or a greater number."})
    return amount_field, margin


def _place(actor, step, siblings, position):
    """Insert into the active sequence. Free occupied slots before the unique index sees moves."""
    if step.active:
        if len(siblings) >= MAX_STEPS:
            raise ValidationError("A form can have up to three active approval steps.")
        if type(position) is not int or not 1 <= position <= len(siblings) + 1:
            raise ValidationError({"position": "Choose a position in the active order."})
        siblings.insert(position - 1, step)
    moved = []
    for index, sibling in enumerate(siblings, 1):
        if sibling is step:
            sibling.position = index
        elif sibling.position != index:
            if not may_edit(actor, sibling):
                raise PermissionDenied
            sibling.position = index
            sibling.revision += 1
            moved.append(sibling)
    if moved:
        # The template lock serializes all writers. No intermediate order is published.
        ids = [s.pk for s in moved]
        if step.pk:
            ids.append(step.pk)
        Step.objects.filter(pk__in=ids).update(active=False)
        Step.objects.bulk_update(moved, ["position", "revision", "active"])


@transaction.atomic
def save_step(
    *,
    actor,
    template_id,
    expected_revision,
    name,
    instructions,
    position,
    key="",
    step_id=None,
    active=True,
    people=(),
    team=None,
    table=None,
    client_approval=False,
    require_signature=False,
    amount_field=None,
    margin=None,
    conditions=None,
    target_hours=None,
    calendar=None,
    reminder_hours=None,
    reason="",
):
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    require_setup(actor)
    people_ids = {person.pk for person in people}
    template = RequestTemplate.objects.select_for_update().get(pk=template_id)
    if type(expected_revision) is not int or template.revision != expected_revision:
        raise ValidationError(STALE)
    # Same definition and location order as form intake. Take all configuration
    # row locks before the rules read gate, which pins the table publication.
    template = definition.lock(template)
    hold_locations()
    calendar = _timing(target_hours, calendar, reminder_hours)
    steps = template.approval_steps.select_for_update()
    current = list(steps.filter(active=True))
    siblings = [s for s in current if s.pk != step_id]
    reason = (reason or "").strip()
    hold_rules()
    if step_id is None:
        if not active:
            raise ValidationError("Add an active approval step.")
        if steps.filter(key=key).exists():
            raise ValidationError({"key": "This form already has a step with this key."})
        step = Step(template=template, key=key)
        before = {}
    else:
        step = steps.filter(pk=step_id).first()
        if not step or not may_edit(actor, step):
            raise PermissionDenied
        if not reason:
            raise ValidationError({"reason": "A reason is required."})
        before = _state(step, step.people.values_list("pk", flat=True))
    step.name = name.strip()
    step.instructions = instructions.strip()
    step.active = active
    if type(client_approval) is not bool:
        raise ValidationError({"client_approval": "Choose whether the client decides."})
    if type(require_signature) is not bool:
        raise ValidationError(
            {"require_signature": "Choose whether the decision needs a signature."}
        )
    if client_approval and require_signature:
        raise ValidationError(
            {"require_signature": "Only staff approval steps can require a signature."}
        )
    step.client_approval = client_approval
    step.require_signature = require_signature
    step.amount_field, step.margin = _client_source(
        step, people=people_ids, team=team, table=table, amount_field=amount_field, margin=margin
    )
    step.table = (
        None if client_approval else _recipients(actor, template, step, people_ids, team, table)
    )
    step.team = team
    if conditions is None or conditions == {} or conditions == EVERY_TICKET:
        step.conditions = {}
    else:
        step.conditions = validate_conditions(conditions, catalog_for(actor, template))
    step.target_hours = target_hours
    step.calendar = calendar
    step.reminder_hours = reminder_hours
    _place(actor, step, siblings, position)
    if before:
        if _state(step, people_ids) == before:
            raise ValidationError("Nothing changed.")
        step.revision += 1
    step.full_clean()
    step.save()
    step.people.set(people_ids)
    template.revision += 1
    template.save(update_fields=["revision"])
    changes = json.loads(
        json.dumps({"before": before, "after": _state(step, people_ids)}, cls=DjangoJSONEncoder)
    )
    record_event(
        actor=actor,
        obj=template,
        action="approval_step.updated" if before else "approval_step.created",
        before={"step": changes["before"], "order": [s.pk for s in current]},
        after={"step": changes["after"], "order": [s.pk for s in siblings]},
        reason=reason,
    )
    return step
