"""One explicit follow-up per failed result, including after the run is signed."""

from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.db.models import Exists, OuterRef
from django.urls import reverse

from accounts.acting import acting_change
from core.audit import record_event
from core.modules import is_enabled
from desk.models import Channel, EntryKind
from desk.selectors import staff_requests
from desk.services import create_request
from jobs.locks import is_lock_unavailable
from nonconformance.models import Source
from nonconformance.selectors import staff_nonconformances
from nonconformance.services import raise_nonconformance
from taxonomy.models import RequestCategory
from taxonomy.services import offered_categories

from . import selectors, services
from .models import FollowUp, ItemResult, Outcome

UNAVAILABLE = "This result can no longer start a follow-up. Review the run."


def categories():
    # No privacy intake or request forms on this page, even for a privileged user.
    return offered_categories().filter(request_templates__isnull=True)


def available(run):
    """For an authorized run. A correction supersedes the original even if both failed."""
    later = ItemResult.objects.filter(run=run, position=OuterRef("position"), pk__gt=OuterRef("pk"))
    return run.results.filter(
        ~Exists(later),
        run__cancelled_at__isnull=True,
        outcome=Outcome.FAILED,
        follow_up__isnull=True,
    )


def for_display(actor, run, results):
    """Keep a previous link with its own result. Never pass an inaccessible target to a page."""
    scoped = selectors.runs(actor).filter(pk=run.pk)
    links = FollowUp.objects.filter(result__run__in=scoped)
    ticket_ids = dict(links.filter(ticket__isnull=False).values_list("result_id", "ticket_id"))
    nc_ids = dict(
        links.filter(nonconformance__isnull=False).values_list("result_id", "nonconformance_id")
    )
    tickets = staff_requests(actor).only("number").in_bulk(ticket_ids.values())
    nc_enabled = is_enabled("nonconformance")
    records = (
        staff_nonconformances(actor).only("number").in_bulk(nc_ids.values()) if nc_enabled else {}
    )
    pending = set(available(run).filter(run__in=scoped).values_list("pk", flat=True))
    for row in results:
        row.has_followup = row.pk in ticket_ids or row.pk in nc_ids
        row.followup_url = row.followup_label = ""
        if ticket := tickets.get(ticket_ids.get(row.pk)):
            row.followup_url = reverse("desk:request-detail", args=[ticket.pk])
            row.followup_label = ticket.number
        elif nc := records.get(nc_ids.get(row.pk)):
            row.followup_url = reverse("nonconformance:detail", args=[nc.pk])
            row.followup_label = nc.number
        row.can_ticket = row.pk in pending
        row.can_nonconformance = row.pk in pending and nc_enabled


def _locked(actor, run, expected_revision, result_id, *, defer_team=False):
    # All results, corrections, cancellation, signing and both openings take this same lock.
    actor, run = services.lock_run(
        actor, run, expected_revision, track=False, defer_team=defer_team
    )
    result = available(run).filter(pk=result_id).first()
    if result is None:
        raise ValidationError(UNAVAILABLE)
    return actor, result


def _link(actor, result, **target):
    link = FollowUp.objects.create(result=result, created_by=actor, **target)
    record_event(
        actor=actor,
        action="checklists.follow_up_created",
        obj=link,
        after={"run_id": result.run_id, "result_id": result.pk},
    )
    return link


@acting_change
def open_ticket(
    *, actor, run, expected_revision, result_id, category_id, drawn_terms, subject, note
):
    # Desk intake takes the category before the routing team. Holding that team's
    # shared lock now could deadlock two openings for the same team and category.
    actor, result = _locked(actor, run, expected_revision, result_id, defer_team=True)
    # A full row lock blocks a new intake form's FK check. Read eligibility in a fresh
    # statement after any wait so a form linked before we got the lock rules this out.
    RequestCategory.objects.select_for_update().filter(pk=category_id).first()
    category = categories().filter(pk=category_id).first()
    if category is None:
        raise ValidationError({"category": "Choose an available ticket category."})
    ticket = create_request(
        actor=actor,
        category=category,
        drawn_terms=drawn_terms or "",
        channel=Channel.INTERNAL,
        subject=subject,
        first_entry_kind=EntryKind.NOTE,
        first_entry_body=services.text("note", note, 4000),
    )
    # If routing chose a different team, do not wait on a team held by another
    # intake. A failure here undoes the ticket and all of its events.
    try:
        services.hold_team_access(actor, result.run, nowait=True)
    except OperationalError as exc:
        if not is_lock_unavailable(exc):
            raise
        raise ValidationError("The checklist team is being updated. Try again.") from exc
    return _link(actor, result, ticket=ticket)


@acting_change
def open_nonconformance(
    *, actor, run, expected_revision, result_id, title, description, severity, laboratory=None
):
    actor, result = _locked(actor, run, expected_revision, result_id)
    record = raise_nonconformance(
        actor=actor,
        title=title,
        description=description,
        severity=severity,
        source=Source.INTERNAL,
        laboratory=laboratory,
    )
    return _link(actor, result, nonconformance=record)
