"""Create and retire immutable schedules. Serialize all activity on a dated run."""

from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404
from django.utils import timezone

from accounts.acting import acting_change, try_hold_access
from accounts.models import User
from core import history
from core.audit import record_event
from core.modules import ModuleOff, lock_enabled
from documents.models import Document
from jobs.locks import share_lock
from locations.quality import resolve_laboratory
from teams.models import Team

from . import selectors
from .history import RUN_FAMILY, TEMPLATE_FAMILY
from .models import ChecklistRun, ChecklistTemplate, Frequency


def text(field, value, limit=2000, *, required=True):
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValidationError({field: "This field is required."})
    value = value.strip()
    if len(value) > limit or "\x00" in value:
        raise ValidationError({field: f"Enter valid text of up to {limit} characters."})
    return value


def _items(items):
    if not isinstance(items, (list, tuple)) or not 1 <= len(items) <= 100:
        raise ValidationError({"items": "Enter between 1 and 100 items."})
    labels = [text("items", item, 200) for item in items]
    if any(len(label.splitlines()) > 1 for label in labels):
        raise ValidationError({"items": "Keep each item on one line."})
    if len(set(label.casefold() for label in labels)) != len(labels):
        raise ValidationError({"items": "Give each item a different name."})
    return labels


def _assignment(person, team):
    if (person is None) == (team is None):
        raise ValidationError({"person": "Choose one staff member or one team."})
    if person is not None:
        pk = person.pk if isinstance(person, User) else None
        if not try_hold_access([pk]):
            raise ValidationError({"person": "Someone is editing this account. Try again."})
        share_lock(User, [pk])
        person = selectors.people().filter(pk=pk).first()
        if person is None:
            raise ValidationError({"person": "Choose an active staff member."})
    else:
        pk = team.pk if isinstance(team, Team) else None
        share_lock(Team, [pk])
        team = selectors.teams().filter(pk=pk).first()
        if team is None:
            raise ValidationError({"team": "Choose an active team."})
    return person, team


def _document(actor, document):
    if document is None:
        return None
    try:
        lock_enabled("documents")
    except ModuleOff:
        raise ValidationError("Controlled documents are no longer available.") from None
    pk = document.pk if isinstance(document, Document) else None
    share_lock(Document, [pk])
    current = selectors.documents(actor).filter(pk=pk).first()
    if current is None:
        raise ValidationError({"document": "Choose an available document."})
    return current


def _check_revision(record, expected):
    if type(expected) is not int or record.revision != expected:
        raise ValidationError("This record changed after you opened it. Reload it before saving.")


def created(actor, record, family, action):
    history.track(family, record, created=True)
    record_event(actor=actor, obj=record, action=f"checklists.{action}", after={"revision": 1})
    return record


def _advance(actor, record, action):
    previous = record.revision
    record.revision += 1
    record.save()
    record_event(
        actor=actor,
        obj=record,
        action=f"checklists.{action}",
        before={"revision": previous},
        after={"revision": record.revision},
    )
    return record


@acting_change
@history.change
def create(
    *,
    actor,
    title,
    items,
    frequency,
    first_due_on,
    person=None,
    team=None,
    laboratory=None,
    document=None,
):
    lock_enabled(selectors.MODULE)
    actor = selectors.require_manager(actor)
    if type(first_due_on) is not date:
        raise ValidationError({"first_due_on": "Enter a valid date."})
    if frequency not in Frequency.values:
        raise ValidationError({"frequency": "Choose how often the checklist repeats."})
    person, team = _assignment(person, team)
    laboratory = resolve_laboratory(laboratory)
    document = _document(actor, document)
    actor = selectors.require_manager(actor)
    template = ChecklistTemplate.objects.create(
        title=text("title", title, 160),
        items=_items(items),
        frequency=frequency,
        first_due_on=first_due_on,
        created_by=actor,
        person=person,
        team=team,
        laboratory=laboratory,
        document=document,
    )
    return created(actor, template, TEMPLATE_FAMILY, "template_created")


@acting_change
@history.change
def retire(*, actor, template, expected_revision, reason):
    lock_enabled(selectors.MODULE)
    selectors.require_manager(actor)
    template = get_object_or_404(ChecklistTemplate.objects.select_for_update(), pk=template.pk)
    actor = selectors.require_manager(actor)
    _check_revision(template, expected_revision)
    if template.retired_at:
        raise ValidationError("This checklist template has already been retired.")
    history.track(TEMPLATE_FAMILY, template)
    template.retired_at = timezone.now()
    template.retired_by = actor
    template.retirement_reason = text("reason", reason)
    return _advance(actor, template, "template_retired")


def hold_team_access(actor, run, *, nowait=False):
    """After the actor and run, hold the team's active status while checking current scope."""
    if run.template.team_id:
        share_lock(Team, [run.template.team_id], nowait=nowait)
    if not selectors.runs(actor).filter(pk=run.pk).exists():
        raise PermissionDenied


def lock_run(actor, run, expected_revision, *, track=True, defer_team=False):
    """Inside an acting change. A link to separate work is outside the run's revision."""
    lock_enabled(selectors.MODULE)
    actor = selectors.staff(actor)
    current = get_object_or_404(
        ChecklistRun.objects.select_related("template").select_for_update(of=("self",)),
        pk=run.pk,
    )
    if defer_team and not track:
        # Ticket routing locks the team's row for update. Take the shared team lock
        # and recheck access after routing to avoid a shared-to-exclusive upgrade.
        if not selectors.runs(actor).filter(pk=current.pk).exists():
            raise PermissionDenied
    else:
        hold_team_access(actor, current)
    _check_revision(current, expected_revision)
    if track:
        history.track(RUN_FAMILY, current)
    return actor, current


def save_run(actor, run, action):
    """After lock_run, commit the result, cancellation or signature to this revision."""
    return _advance(actor, run, action)
