"""Create, edit or permanently retire a template with its attributed history."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.acting import hold_actor
from core.audit import record_event, snapshot
from jobs.locks import share_lock
from teams.models import Team

from .models import DUPLICATE, ReplyTemplate
from .selectors import can_manage


def _manager(actor):
    current = hold_actor(actor)
    if not can_manage(current):
        raise PermissionDenied
    return current


def _fields(template, name, kind, text, team):
    if team is not None:
        share_lock(Team, [team.pk])
        team = Team.objects.filter(pk=team.pk, is_active=True).first()
        if team is None:
            raise ValidationError({"team": "Choose an active team or all staff."})
    template.name = (name or "").strip()
    template.kind = kind
    template.text = (text or "").strip()
    template.team = team


def _snapshot(template):
    return {**snapshot(template), "team_name": template.team.name if template.team_id else ""}


def _save(template, actor, action, *, before=None, reason=""):
    template.updated_by = actor
    template.full_clean()
    try:
        template.save()
    except IntegrityError as error:
        # A concurrent creation or rename can take the same name after full_clean.
        if error.__cause__.diag.constraint_name == "desk_reply_template_name":
            raise ValidationError({"name": DUPLICATE}) from error
        raise
    record_event(
        actor=actor,
        obj=template,
        action=action,
        before=before,
        after=_snapshot(template),
        reason=reason,
    )
    return template


def _change(template_id, expected_revision, reason):
    template = ReplyTemplate.objects.select_for_update().get(pk=template_id)
    if template.retired_at:
        raise ValidationError("This template is retired.")
    if type(expected_revision) is not int or template.revision != expected_revision:
        raise ValidationError("This template changed. Reload and review it before saving.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "Explain why you are changing this template."})
    return template, _snapshot(template), reason


@transaction.atomic
def create(*, actor, name, kind, text, team=None):
    actor = _manager(actor)
    template = ReplyTemplate()
    _fields(template, name, kind, text, team)
    return _save(template, actor, "desk.reply_template_created")


@transaction.atomic
def update(*, actor, template_id, expected_revision, reason, name, kind, text, team=None):
    actor = _manager(actor)
    template, before, reason = _change(template_id, expected_revision, reason)
    _fields(template, name, kind, text, team)
    if all(before[field] == getattr(template, field) for field in ("name", "kind", "text")) and (
        template.team_id == before["team"]
    ):
        raise ValidationError("Change at least one detail before saving.")
    template.revision += 1
    return _save(template, actor, "desk.reply_template_changed", before=before, reason=reason)


@transaction.atomic
def retire(*, actor, template_id, expected_revision, reason):
    actor = _manager(actor)
    template, before, reason = _change(template_id, expected_revision, reason)
    template.retired_at = timezone.now()
    template.revision += 1
    return _save(template, actor, "desk.reply_template_retired", before=before, reason=reason)
