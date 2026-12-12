"""Change control. Every save holds the actor, module and record through its history entry."""

from datetime import date

from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone

from accounts.acting import hold_actor, share_access
from accounts.models import User
from core import history
from core.audit import record_event
from core.modules import ModuleOff, lock_enabled
from documents.models import Document, Version
from documents.services import MODULE, day_of, one_day
from jobs.locks import share_lock
from training.models import TrainingRecord, TrainingRevision
from training.services import _text

from . import selectors
from .models import ChangeDocument, ChangePlan, ChangeRecord, ChangeState, TrainingNeed

# Closure posts one field per item plus the page controls. Leave room below Django’s
# default limit of 1,000 request fields.
MAX_WORK = 500


def _manager(actor):
    current = hold_actor(actor)
    lock_enabled(MODULE)
    return selectors.require_manager(current)


def lock_change(actor, change, expected_revision):
    """Open the locked history boundary for editing, signing or disposition."""
    current = _manager(actor)
    record = get_object_or_404(ChangeRecord.objects.select_for_update(), pk=change.pk)
    if type(expected_revision) is not int or expected_revision != record.revision:
        raise ValidationError(
            "The change record was updated. Reload it and review the current plan."
        )
    history.track("change_control", record)
    return current, record, selectors.current_plan(record)


def _event(actor, change, action):
    # Keep descriptions, reasons and linked records inside the authorized history.
    record_event(
        actor=actor,
        action=f"documents.change_{action}",
        obj=change,
        before={"revision": change.revision - 1} if change.revision > 1 else {},
        after={"revision": change.revision},
    )


def save_change(actor, change, action, reason):
    """Finish a transition inside the transaction opened by the calling service."""
    _text("reason", reason)
    change.revision += 1
    change.save()
    _event(actor, change, action)
    return change


def _hold_plan_accounts(actor, approver):
    # Take account gates together in the same order used by role removal.
    pk = approver.pk if isinstance(approver, User) else None
    share_access([getattr(actor, "pk", None), pk])


def _documents(actor, items):
    ids = [item.pk if isinstance(item, Document) else None for item in items]
    if None in ids or len(ids) != len(set(ids)):
        raise ValidationError({"documents": "Choose each affected document only once."})
    share_lock(Document, ids)
    selected = list(selectors.documents(actor).filter(pk__in=ids))
    if len(selected) != len(ids):
        raise ValidationError({"documents": "Choose documents that have not been retired."})
    return selected


def _training_on():
    try:
        lock_enabled("training")
    except ModuleOff as exc:
        raise ValidationError("Training must be on to add or complete training work.") from exc


def _plan(
    actor,
    previous,
    *,
    title,
    description,
    rationale,
    impact,
    approver,
    effective_on,
    deviation=False,
    justification="",
    ends_on=None,
    scope_limit="",
    documents=(),
    training_topics=(),
):
    pk = approver.pk if isinstance(approver, User) else None
    if (
        not share_lock(User, [pk], mode="key share")
        or not selectors.managers().filter(pk=pk).exists()
    ):
        raise ValidationError({"approver": "Choose an active supervisor or administrator."})
    if type(effective_on) is not date:
        raise ValidationError({"effective_on": "Enter the effective date."})
    if type(deviation) is not bool:
        raise ValidationError({"deviation": "Choose whether this is a planned deviation."})
    justification = _text("justification", justification, required=deviation)
    scope_limit = _text("scope_limit", scope_limit, 500, required=False)
    if not deviation and (justification or ends_on is not None or scope_limit):
        raise ValidationError("Only a planned deviation can have a justification or limits.")
    if ends_on is not None and (type(ends_on) is not date or ends_on < effective_on):
        raise ValidationError({"ends_on": "Enter the effective date or a later date."})
    if deviation and ends_on is None and not scope_limit:
        raise ValidationError({"scope_limit": "Give a scope limit or an end date."})
    fields = {
        "title": _text("title", title, 160),
        "description": _text("description", description),
        "rationale": _text("rationale", rationale),
        "impact": _text("impact", impact),
        "approver_id": pk,
        "effective_on": effective_on,
        "deviation": deviation,
        "justification": justification,
        "ends_on": ends_on,
        "scope_limit": scope_limit,
    }
    if not isinstance(training_topics, (list, tuple)):
        raise ValidationError({"training_topics": "Enter one topic per line."})
    if not isinstance(documents, (tuple, list)):
        raise ValidationError({"documents": "Choose the affected documents."})
    if len(documents) + len(training_topics) > MAX_WORK:
        raise ValidationError(f"Choose at most {MAX_WORK} documents and training topics in total.")
    topics = [_text("training_topics", topic, 200) for topic in training_topics]
    if any(len(topic.splitlines()) != 1 for topic in topics):
        raise ValidationError({"training_topics": "Enter one topic per line."})
    if len({topic.casefold() for topic in topics}) != len(topics):
        raise ValidationError({"training_topics": "Enter each training topic only once."})
    former = list(previous.training.values_list("topic", flat=True)) if previous else []
    if set(topics).difference(former):
        _training_on()
    selected = _documents(actor, documents)
    if (
        previous
        and all(getattr(previous, key) == value for key, value in fields.items())
        and topics == former
        and list(previous.documents.values_list("document_id", "number", "title"))
        == [(item.pk, item.number, item.title) for item in selected]
    ):
        raise ValidationError("Change at least one detail of the draft.")
    return fields, selected, topics


def _append(actor, change, fields, documents, topics):
    plan = ChangePlan.objects.create(
        record=change, number=change.revision, created_by=actor, **fields
    )
    ChangeDocument.objects.bulk_create(
        [
            ChangeDocument(plan=plan, document=item, number=item.number, title=item.title)
            for item in documents
        ]
    )
    TrainingNeed.objects.bulk_create([TrainingNeed(plan=plan, topic=topic) for topic in topics])


@transaction.atomic
@history.change
def create(*, actor, approver, origin=None, origin_revision=None, **fields):
    _hold_plan_accounts(actor, approver)
    current = _manager(actor)
    if origin is not None:
        from .origin import hold_origin

        origin = hold_origin(current, origin, origin_revision)
    proposal = _plan(current, None, approver=approver, **fields)
    change = ChangeRecord.objects.create(created_by=current, origin=origin)
    history.track("change_control", change, created=True)
    _append(current, change, *proposal)
    _event(current, change, "created")
    return change


@transaction.atomic
@history.change
def edit(*, actor, change, expected_revision, reason, approver, **fields):
    _hold_plan_accounts(actor, approver)
    current, record, plan = lock_change(actor, change, expected_revision)
    if record.state != ChangeState.DRAFT:
        raise ValidationError("Only a draft can be edited.")
    proposal = _plan(current, plan, approver=approver, **fields)
    save_change(current, record, "edited", reason)
    _append(current, record, *proposal)
    return record


@transaction.atomic
@history.change
def withdraw(*, actor, change, expected_revision, reason):
    current, record, _ = lock_change(actor, change, expected_revision)
    if record.state not in (ChangeState.DRAFT, ChangeState.APPROVED):
        raise ValidationError("Only a draft or an approved change can be withdrawn.")
    record.withdrawal_reason = _text("reason", reason)
    record.withdrawn_by = current
    record.withdrawn_at = timezone.now()
    record.state = ChangeState.WITHDRAWN
    return save_change(current, record, "withdrawn", reason)


def _check_selection(selection, required):
    if (
        not isinstance(selection, dict)
        or selection.keys() != required
        or any(
            type(pk) is not int or not 0 < pk < 2**63 for pk in (*selection, *selection.values())
        )
    ):
        raise ValidationError("Provide evidence for every item in the approved plan.")


def _lock_evidence(versions, training):
    # Corrections lock the training record before inspecting a linked document
    # version. Hold these same rows in key order, then reread the current revisions.
    if training:
        ids = TrainingRevision.objects.filter(pk__in=training.values()).values("record_id")
        list(TrainingRecord.objects.select_for_update().filter(pk__in=ids).order_by("pk"))
        share_lock(TrainingRevision, training.values())
    share_lock(Document, versions)
    share_lock(Version, versions.values())


@transaction.atomic
@history.change(reason_field="completion_note")
def close(*, actor, change, expected_revision, versions, training, completion_note):
    from .signing import intact

    current, record, plan = lock_change(actor, change, expected_revision)
    if record.state != ChangeState.APPROVED or not intact(record):
        raise ValidationError("Closing requires a valid approval for this plan.")
    record.completion_note = _text("completion_note", completion_note)
    documents = list(plan.documents.all())
    needs = list(plan.training.all())
    if needs:
        _training_on()
    _check_selection(versions, {item.document_id for item in documents})
    _check_selection(training, {item.pk for item in needs})
    _lock_evidence(versions, training)
    record.closed_at = timezone.now()
    record.closed_on = day_of(record.closed_at)
    if plan.effective_on > record.closed_on:
        raise ValidationError("Wait until the effective date to close this change.")
    with one_day(record.closed_on):
        if versions and versions != dict(
            selectors.versions(current)
            .filter(document_id__in=versions)
            .values_list("document_id", "pk")
        ):
            raise ValidationError("An effective document version changed. Review the plan again.")
        if training and set(training.values()) != set(
            selectors.sessions(current)
            .filter(pk__in=training.values())
            .values_list("pk", flat=True)
        ):
            raise ValidationError("Choose the current revision of each completed training session.")
    record.closed_by = current
    record.state = ChangeState.CLOSED
    save_change(current, record, "closed", record.completion_note)
    for item in documents:
        item.version_id = versions[item.document_id]
    for need in needs:
        need.evidence_id = training[need.pk]
    ChangeDocument.objects.bulk_update(documents, ["version"])
    TrainingNeed.objects.bulk_update(needs, ["evidence"])
    return record
