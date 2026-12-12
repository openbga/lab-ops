"""Dispatch at explicit transaction boundaries. An automated action never dispatches an event."""

from dataclasses import dataclass

from django.db import connection

from core.audit import record_event
from desk.models import AuthorCapacity, EntryKind, RequestEntry, Status
from service_levels import hooks as clock_hooks

from . import engine
from .actor import system_account
from .facts import Facts, approval_facts, ticket_facts
from .models import Event, Outcome, RuleRevision, RuleRun


@dataclass(frozen=True, slots=True)
class Pending:
    revisions: tuple[RuleRevision, ...]
    previous: Facts


def before_change(request, events, *, revisions=None):
    """Call after authorization and locking, before changing the ticket or its answers."""
    if revisions is None:
        revisions = engine.published(events)
    if revisions:
        return Pending(tuple(revisions), ticket_facts(request))
    return None


def after_change(*, request, actor, pending, events, clock_pending=False, keep_team=False):
    """The caller has advanced the ticket revision. A properties edit recalculates the
    service clock once, from the final category and priority, after this pass."""
    if pending is None:
        return 0
    revisions = [r for r in pending.revisions if r.event in events]
    if not revisions:
        return 0
    return _execute(
        request,
        revisions,
        actor=actor,
        facts=ticket_facts(request, previous=pending.previous),
        clock_pending=clock_pending,
        explicit_team=keep_team,
    )


def route_new(request, *, actor, explicit_team):
    """After the ticket's form has been stored but before starting its first service clocks."""
    revisions = engine.published([Event.CREATED])
    if not revisions:
        return 0
    return _execute(
        request,
        revisions,
        actor=actor,
        facts=ticket_facts(request),
        explicit_team=explicit_team,
        intake=True,
    )


def approval_decided(ticket, *, actor, outcome, step_key):
    """After the human decision, before advancing waits, updating clocks or sending notices."""
    revisions = engine.published([Event.APPROVAL])
    if not revisions:
        return 0
    return _execute(
        ticket,
        revisions,
        actor=actor,
        facts=approval_facts(ticket, outcome=outcome, step_key=step_key),
        clock_pending=True,
    )


def fire_timed(*, request, revisions, occurrence, now):
    """The timer job holds the ticket and supplies the due, previously unprocessed rules."""
    if not occurrence or not now:
        raise ValueError("A scheduled pass needs an occurrence and a count time.")
    if request.status == Status.CLOSED or not revisions:
        return 0
    return _execute(
        request, revisions, actor=None, facts=ticket_facts(request), occurrence=occurrence
    )


def _assignment(request, actor, team, *, intake):
    """A rule can transfer work to a queue, but can never choose a person."""
    from desk.services import _event, transfer_laboratory

    before = {"team_id": request.team_id, "assignee_id": request.assignee_id}
    if intake and team.laboratory_id != request.laboratory_id:
        before["laboratory_id"] = request.laboratory_id
        transfer_laboratory(request=request, actor=actor, team=team, reason="", initial=True)
    elif not intake and team.laboratory_id != request.laboratory_id:
        raise engine.Busy("The destination laboratory changed. Review the ticket and try again.")
    after = {"team_id": team.pk, "assignee_id": None}
    if "laboratory_id" in before:
        after["laboratory_id"] = request.laboratory_id
    request.team = team
    request.assignee = None
    _event(
        request,
        actor,
        "assigned",
        **after,
        old_team_id=before["team_id"],
        old_assignee_id=before["assignee_id"],
    )
    record_event(
        actor=actor,
        action="request.assigned",
        obj=request,
        before=before,
        after=after,
        reason="A ticket rule changed the team.",
    )


def _write_destination(request, actor, decision, *, clock_pending, scheduled, intake):
    """Write only the final team and priority, before selecting notification recipients."""
    fields = []
    old_priority = request.priority
    if request.team_id != decision.team.pk:
        _assignment(request, actor, decision.team, intake=intake)
        if intake:
            fields.append("laboratory")
        fields.extend(("team", "assignee"))
    if request.priority != decision.priority:
        request.priority = decision.priority
        fields.append("priority")
    if scheduled:
        request.revision += 1
        fields.extend(("revision", "updated_at"))
    if fields:
        request.save(update_fields=fields)
    if not clock_pending and old_priority != request.priority:
        clock_hooks.request_changed(request, previous={"priority": old_priority})


def _applied(request, actor, step):
    from desk.services import _event

    revision = step.revision
    data = {
        "rule_id": revision.rule_id,
        "rule_revision_id": revision.pk,
        "revision": revision.number,
        "trigger": revision.event,
    }
    if step.team:
        data["team_id"] = step.team.pk
    if step.priority:
        data["priority"] = step.priority
    if step.table_row:
        data.update(table_version_id=step.table_version.pk, table_row=step.table_row.number)
    if revision.note:
        entry = RequestEntry.objects.create(
            request=request,
            kind=EntryKind.NOTE,
            body=revision.note,
            author=actor,
            author_capacity=AuthorCapacity.LABORATORY,
        )
        record_event(
            actor=actor,
            action="entry.added",
            obj=entry,
            after={"kind": entry.kind, "rule_revision_id": revision.pk},
        )
        data["note_id"] = entry.pk
    if revision.notify:
        from .notices import tell

        data["notified"] = tell(request=request, revision=revision, actor=actor)
    _event(request, actor, "rule_applied", **data)
    record_event(actor=actor, action="request.rule_applied", obj=request, after=data)
    return data.get("notified", 0)


def _execute(
    request,
    revisions,
    *,
    actor,
    facts,
    intake=False,
    explicit_team=False,
    occurrence="",
    clock_pending=False,
):
    if not connection.in_atomic_block:
        raise RuntimeError("Ticket rules must share the originating transaction.")
    decision = engine.decide(
        revisions,
        facts,
        team=request.team,
        priority=request.priority,
        laboratory_id=request.laboratory_id,
        explicit_team=explicit_team,
        occurrences=occurrence if isinstance(occurrence, dict) else None,
    )
    applies = any(step.outcome == Outcome.APPLIED for step in decision.steps)
    # Creation is attributed to its author. Further automatic changes have their own
    # non-interactive identity. A nonmatch keeps the event initiator in its run list.
    initiator = actor
    old_team_id = request.team_id
    if not actor or (applies and not intake):
        actor = system_account(nowait=True)
        if actor is None:
            raise engine.Busy("Ticket automation is busy. Please try again.")
    if applies:
        _write_destination(
            request,
            actor,
            decision,
            clock_pending=intake or clock_pending,
            scheduled=bool(occurrence),
            intake=intake,
        )
        # A direct assignment already notifies followers from the final, routed state.
        if (
            not intake
            and old_team_id != request.team_id
            and not any(revision.event == Event.ASSIGNED for revision in revisions)
        ):
            from desk.notifications import followers_changed

            followers_changed(request, (initiator or actor).pk, "follow_assignment")
    runs = []
    for step in decision.steps:
        revision = step.revision
        applied = step.outcome == Outcome.APPLIED
        notified = _applied(request, actor, step) if applied else 0
        runs.append(
            RuleRun(
                request=request,
                actor=actor,
                rule_id=revision.rule_id,
                revision=revision,
                event=revision.event,
                outcome=step.outcome,
                matched=step.matched,
                team=step.team,
                priority=step.priority,
                table_version=step.table_version,
                table_row=step.table_row,
                occurrence=(
                    occurrence[revision.rule_id] if isinstance(occurrence, dict) else occurrence
                ),
                noted=applied and bool(revision.note),
                notified=notified,
            )
        )
    RuleRun.objects.bulk_create(runs)
    return len(runs)
