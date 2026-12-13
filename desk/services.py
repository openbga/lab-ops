"""Changes to requests. Each change locks the request, rechecks its revision, writes its timeline
entries and an attributed audit event in the same transaction, then calls the service-clock and
notification hooks (docs/architecture.md "Services and hooks").

Intake, entries, assignment, status, properties,
complaints, reply withdrawal and the bulk actions of the request list.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from accounts.acting import acting_change, try_hold_access
from accounts.roles import has_capability, require_staff
from clients.models import Client, ClientContact, ClientSite
from clients.portal import current_access
from core.audit import record_event, snapshot
from core.countries import country_code
from jobs.actor import is_system_account
from jobs.locks import share_lock
from locations.models import hold_locations, locations_enabled, region_for_country
from region_access.clients import staff_clients
from region_access.scope import may_read_location
from routing import actions as rule_actions
from routing.engine import published
from routing.models import Event, Outcome, RuleRun
from service_levels import hooks as clock_hooks
from taxonomy import terms
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership, ensure_default_team
from webhooks import tickets as ticket_webhooks

from . import notifications
from .models import (
    NUMBER_PREFIX,
    AuthorCapacity,
    Channel,
    ComplaintDecision,
    ComplaintReview,
    ContactChannel,
    ContactDirection,
    ContactOutcome,
    EntryKind,
    HandoverOutcome,
    RequestEntry,
    ServiceRequest,
    ShiftHandover,
    ShiftHandoverEnd,
    Status,
)
from .permissions import is_supervisor, may_transfer
from .portal_scope import check_portal_site, portal_requests, raised_by
from .selectors import locked_in_scope, staff_requests

# Staff may set these with an entry; resolving and closing need their own service.
ENTRY_STATUSES = frozenset({Status.OPEN, Status.WAITING_CLIENT, Status.WAITING_THIRD_PARTY})
# A client reply sends the request back to the laboratory from these.
REOPENED_BY_CLIENT = frozenset({Status.WAITING_CLIENT, Status.RESOLVED})
STALE = "This ticket changed. Reload it and review the latest entries."


def is_portal_account(user):
    return user.is_authenticated and user.client_id is not None


def _text(value, field, label, limit=None):
    value = (value or "").strip()
    if not value:
        raise ValidationError({field: f"{label} is required."})
    if limit and len(value) > limit:
        raise ValidationError({field: f"{label} takes at most {limit} characters."})
    return value


def _event(request, actor, action, *, capacity="", **data):
    return RequestEntry.objects.create(
        request=request,
        kind=EntryKind.EVENT,
        author=actor,
        author_capacity=capacity,
        event_action=action,
        event_data=data,
    )


def _check_category(category, *, portal, drawn_terms=None, hold_previous=None):
    """The category as it stands now (not as a form loaded it): an active category in an active
    group; for a portal account also one clients may raise. The write boundary for staff and
    portal intake and for recategorizing.

    `drawn_terms`, when given, is what the page told the person about the category's protection
    and routing (taxonomy.terms); the write is refused if the category no longer matches it. The
    comparison is made under the row lock, so a setup change either comes first and refuses the
    write or waits for it."""
    # Locked by its id alone; its group and default team are read afterwards, in new statements.
    # A lock taken through a join would, for a row it waited for, be rechecked against the joined
    # rows read before the wait (selectors.locked_in_scope): a category moved to another group
    # meanwhile would come back without one.
    # When a move also clears a problem reason, keep the old access decision stable.
    # Take the two category locks in one order even for moves in opposite directions.
    locked = RequestCategory.objects.select_for_update(no_key=True)
    if hold_previous:
        current = locked.order_by("pk").in_bulk([category.pk, hold_previous]).get(category.pk)
    else:
        current = locked.filter(pk=category.pk).first() if category.pk else None
    if current is None or current.parent_id is None:
        raise ValidationError({"category": "Choose a category, not a group."})

    # Its group held too (FOR SHARE, after the category, as a request form's definition holds
    # it), so a group retired meanwhile either came first and is read here, or waits.
    share_lock(RequestCategory, [current.parent_id])
    if not current.is_active or not current.parent.is_active:
        raise ValidationError({"category": "This category is no longer used."})
    if portal and (not current.client_may_raise or current.preset == "privacy"):
        raise ValidationError({"category": "Choose one of the categories offered to clients."})
    if drawn_terms is not None:
        terms.check(current, drawn_terms, portal=portal)
    return current


def _held_record(model, record, field):
    if record is None:
        return None
    if not share_lock(model, [record.pk]):
        raise ValidationError({field: "This record is no longer available."})
    return model.objects.get(pk=record.pk)


def _country(value):
    code = country_code(value) if isinstance(value, str) else None
    if code is None:
        raise ValidationError({"country": "Choose a country from the list."})
    return code


def _intake_country(client, site, contact, country):
    # Forms and callers can carry old copies. Hold the rows before taking the ticket's
    # snapshot so a concurrent directory edit either comes first or waits for the ticket.
    client = _held_record(Client, client, "client")
    site = _held_record(ClientSite, site, "site")
    contact = _held_record(ClientContact, contact, "contact")
    if client is not None and not client.is_active:
        raise ValidationError({"client": "This organization is inactive."})
    if site is not None and (client is None or site.client_id != client.pk):
        raise ValidationError({"site": "Choose a site of the ticket's organization."})
    if site is not None and not site.is_active:
        raise ValidationError({"site": "This site is inactive."})
    if contact is not None and (client is None or contact.client_id != client.pk):
        raise ValidationError({"contact": "Choose a contact of the ticket's organization."})
    if contact is not None and not contact.is_active:
        raise ValidationError({"contact": "This contact is inactive."})
    return _country((site and site.country) or (client and client.country) or country)


def _locked_team(team):
    """The team as it stands now, locked until the transaction ends (None if it is gone)."""
    return Team.objects.select_for_update(no_key=True).filter(pk=team.pk).first()


def _active_team(current):
    """`current` (a reading taken under its lock), if it may receive tickets."""
    if current is None or not current.is_active:
        raise ValidationError({"team": "This team is inactive."})
    return current


def _current_team(team):
    """The team as it stands now, locked: an earlier copy's active flag is not trusted."""
    return _active_team(_locked_team(team))


class HeldAssignee:
    """A person as an assignment reads them under its locks: the account, the roles held with it
    (accounts.roles.held_roles) and whether the account is a member of the team named by
    `team_id`. Every row stays locked until the transaction ends, so a decision taken later from
    this reading still holds when the assignment commits."""

    def __init__(self, user_id, account, roles):
        self.user_id, self.account, self.roles = user_id, account, frozenset(roles)
        self.team_id, self.member = None, False

    def hold_membership(self, team):
        """Read and lock the account's membership of `team`, after the account and its roles."""
        self.team_id = team.pk
        self.member = (
            self.account is not None
            and TeamMembership.objects.select_for_update(no_key=True)
            .filter(team_id=team.pk, user=self.account)
            .exists()
        )
        return self


def _held_assignee(assignee, team=None):
    """Read and lock, in this order, `assignee`'s account, its roles and, with `team`, its
    membership of that team. Nothing is decided here (_eligible_assignee)."""
    from accounts.models import User
    from accounts.roles import held_roles

    current = User.objects.select_for_update(no_key=True).filter(pk=assignee.pk).first()
    # The roles the decision rests on, read and held in one statement until the assignment
    # commits: removing one waits, and one granted after the reading does not count.
    roles = held_roles(current, mode="key share") if current is not None else set()
    held = HeldAssignee(assignee.pk, current, roles)
    return held.hold_membership(team) if team is not None else held


def _eligible_assignee(held, team):
    """The account of `held` if it may be assigned in `team`: an active staff account with a staff
    role and an active member of that team, as read under the locks."""
    from accounts.roles import ROLES
    from jobs.actor import is_system_account

    current = held.account
    if not (
        current is not None
        and not is_system_account(current)  # it does no work, even if someone gave it a role
        and held.roles.intersection(ROLES)  # a member without a staff role cannot open the ticket
        and current.is_active
        and current.client_id is None
        and held.team_id == team.pk
        and held.member
    ):
        raise ValidationError({"assignee": "Choose an active member of the ticket's team."})
    return current


def _current_assignee(assignee, team):
    """The assignee as it stands now: an active staff account and an active member of `team`.
    The account, its roles and the membership stay locked until the transaction ends."""
    return _eligible_assignee(_held_assignee(assignee, team), team)


def _hold_assignment(team, assignee):
    """Lock the rows of the person an assignment names, before any ticket: the account, its roles
    and its membership of `team`. Returns the reading (HeldAssignee), or None without an assignee;
    nothing is decided here.

    Ending a person's work starts from the same rows and then locks that person's tickets: a
    deactivation updates the account (desk.signals), a removal locks the membership
    (teams.services.remove_member), and both then return the person's tickets to the queue
    (release_assignments). With an assignment taking the person's rows before the tickets too,
    the two never wait for each other in a cycle: whichever comes second waits for the person's
    rows. An assignment that comes second reads the account or membership as the other change
    left it and is refused; an ending that comes second finds the new assignment and returns it to
    the queue. Only the person's rows are held this early: the team is locked after the tickets,
    as the other ticket services lock what they need after the ticket, so an assignment waiting
    for a busy ticket holds up nothing but work about the same person.

    The caller decides after the tickets' locks and the actor's recheck (_assign), so who asks is
    answered before what is wrong with the choice."""
    return _held_assignee(assignee, team) if assignee is not None else None


def _current_default_team():
    """The default team as it stands now, locked. A move of the default (teams.services) locks the
    team it moves from, so one in progress makes this wait; the team is then read again, and if it
    is no longer the default, the new default is taken instead. On a database with no default,
    ensure_default_team makes one; if another session made one first, that one is read."""
    for _attempt in range(3):
        try:
            with transaction.atomic():
                chosen = ensure_default_team()
        except IntegrityError:  # team_one_default: another session's default committed first
            continue
        team = Team.objects.select_for_update(no_key=True).filter(pk=chosen.pk).first()
        if team is not None and team.is_default:
            if not team.is_active:
                raise ValidationError({"team": "This team is inactive."})
            return team
    raise ValidationError({"team": "The default team is being changed. Try again."})


def _intake_team_id(team, category):
    """The id of the team a new request in `category` goes to, read without a lock: the caller's
    team, else the category's default team, else the default team (None on a database without
    one yet). _team_and_assignee decides the team again under the locks."""
    if team is not None:
        return team.pk
    default_id = (
        RequestCategory.objects.filter(pk=category.pk)
        .values_list("default_team_id", flat=True)
        .first()
    )
    if default_id is not None:
        return default_id
    return Team.objects.filter(is_default=True).values_list("pk", flat=True).first()


def hold_intake_assignee(*, team, assignee, category):
    """For a new request naming `assignee`: lock that person's rows (account, roles and membership
    of the team the request goes to) before anything else the intake locks, the category and a
    request form's definition included, as an assignment locks the person's rows before anything
    else (_hold_assignment). An intake that waits for the person then holds nothing that someone
    waiting on that person needs. Returns the reading (HeldAssignee), or None without an assignee.

    create_request calls it first. A caller that takes other locks before create_request (the
    staff intake page, which locks the request form's definition) calls it before them, in the
    same transaction; create_request's own call then finds the rows already held."""
    if assignee is None:
        return None
    team_id = _intake_team_id(team, category)
    return _held_assignee(assignee, Team(pk=team_id) if team_id is not None else None)


def _team_and_assignee(team, held, category):
    """The team and assignee for a new request, from current state: the caller's team, else
    the category's current default team, else the default team. `held` is the assignee as
    hold_intake_assignee read and holds them, or None."""
    if team is None and category.default_team is None:
        team = _current_default_team()
    else:
        team = _current_team(team or category.default_team)
    assignee = None
    if held is not None:
        if held.team_id != team.pk:
            # The routing changed between the reading the person's locks were taken for and the
            # one under the category's lock; the membership of the new team is not locked
            # after the category (one order: the person's rows first).
            raise ValidationError(
                {"assignee": "The ticket's team changed while it was saved. Choose again."}
            )
        assignee = _eligible_assignee(held, team)
        _check_privacy_assignee(category, assignee)
    return team, assignee


def _check_privacy_assignee(category, assignee):
    if category.preset == "privacy":
        if not try_hold_access([assignee.pk]):
            raise ValidationError({"assignee": "This person's access is changing. Try again."})
        if not has_capability(assignee, "view_patient_information"):
            raise ValidationError({"assignee": "Choose a person who can view patient information."})


def _contact_fields(contact):
    """The four fields of a logged contact, validated."""
    contact = contact or {}
    fields = {
        "contact_direction": (contact.get("direction"), ContactDirection, "Direction"),
        "contact_channel": (contact.get("channel"), ContactChannel, "Channel"),
        "contact_outcome": (contact.get("outcome"), ContactOutcome, "Outcome"),
    }
    values = {}
    for name, (value, choices, label) in fields.items():
        if value not in choices.values:
            raise ValidationError({name: f"{label} is required."})
        values[name] = value
    values["contact_with"] = (contact.get("with_whom") or "").strip()[:160]
    return values


_CREATED = "_vr_created_requests"


def _transaction_id(conn):
    """PostgreSQL's id of the open top-level transaction: the same inside every savepoint of it,
    never reused (64-bit), and different on another connection."""
    with conn.cursor() as cursor:
        cursor.execute("SELECT pg_current_xact_id()::text")
        return cursor.fetchone()[0]


def _remember_created(request):
    """Record that `request` was created in the transaction now open on this thread's database
    connection. Things that may only be added with a new request (its opening entry's files) ask
    created_in_current_transaction."""
    conn = transaction.get_connection()
    current = _transaction_id(conn)
    created = {pk: xid for pk, xid in getattr(conn, _CREATED, {}).items() if xid == current}
    created[request.pk] = current
    setattr(conn, _CREATED, created)


def created_in_current_transaction(request):
    """Whether `request` was created by create_request in the transaction still open on this
    thread's connection, and still exists in it.

    The record lives on the thread's own connection, never the shared proxy, so another connection
    does not see it. It names PostgreSQL's transaction id, so it no longer matches once that
    transaction has ended, and the request row must still be there, so a creation undone by a
    rolled-back savepoint does not count."""
    conn = transaction.get_connection()
    if not conn.in_atomic_block:
        return False
    marked = getattr(conn, _CREATED, {}).get(request.pk)
    return (
        marked is not None
        and marked == _transaction_id(conn)
        and ServiceRequest.objects.filter(pk=request.pk).exists()
    )


def _creator_after_locks(actor, *, portal, site):
    """The creating account read again after the creation's locks (the assignee's, the
    category's, the team's), as settle does for a change to a ticket: a staff account deactivated
    or left without a staff role while the creation waited is refused (current_staff); a portal
    account must still be active, of the same organization, and allowed the chosen site."""
    from accounts.models import User

    if not portal:
        return current_staff(actor)
    current = User.objects.filter(
        pk=actor.pk, is_active=True, client_id=actor.client_id, client__isnull=False
    ).first()
    if current is None:
        raise PermissionDenied("This account is inactive.")
    check_portal_site(current, site)
    return current


@acting_change
def create_request(
    *,
    actor,
    category,
    subject,
    first_entry_kind,
    first_entry_body,
    channel,
    client=None,
    site=None,
    country="",
    contact=None,
    reported_by="",
    priority=None,
    team=None,
    assignee=None,
    client_reference="",
    follow_up_of=None,
    on_created=None,
    drawn_terms=None,
    held_assignee=None,
    assistant_connection_id=None,
):
    """Create a request with its first entry and return it.

    `held_assignee`: the reading hold_intake_assignee returned to a caller that locked the
    assignee before its own locks, in this transaction; the person's rows are then not read again.

    `on_created(request)`, when given, runs in the same transaction after the request, its first
    entry and its audit event are written and before the clock and notification hooks: the seam
    for values another app keeps with the request (request-type fields). Whatever it raises undoes
    the whole creation.

    Staff: any staff role; any channel; the first entry is a reply or a note. With locations
    configured, intake never chooses a team or assignee. A client portal
    account: the organization is its own, the channel is the portal, the first entry is a reply,
    the category must be one clients may raise, the site must be in its scope, priority may only
    be raised to High ("urgent"), and team and assignee are not its to choose.

    A page that draws categories passes `drawn_terms`, the taxonomy.terms value it carried: the
    creation is refused when the category's protection or routing differs from what it showed.

    For an assistant, staff log an organization's ticket with a note, and portal accounts
    submit a service form. Return the ticket and opening entry for the receipt.
    """
    portal = is_portal_account(actor)
    if assistant_connection_id is not None:
        if (
            team is not None
            or assignee is not None
            or held_assignee is not None
            or priority is not None
            or follow_up_of is not None
            or contact is not None
            or reported_by
            or country
            or client_reference
            or (channel == Channel.PORTAL) != portal
            or first_entry_kind != (EntryKind.REPLY if portal else EntryKind.NOTE)
            or (on_created is not None) != portal
            or (not portal and (client is None or drawn_terms is None))
        ):
            raise PermissionDenied
    if portal:
        if not actor.is_active:
            raise PermissionDenied("This account is inactive.")
        if client is not None and client.pk != actor.client_id:
            raise PermissionDenied("A client account raises tickets for its own organization.")
        if team is not None or assignee is not None:
            raise PermissionDenied("The laboratory routes client tickets.")
        client = actor.client
        channel, first_entry_kind = Channel.PORTAL, EntryKind.REPLY
        if priority not in (None, Priority.HIGH):
            raise ValidationError({"priority": "Mark the ticket urgent or leave it."})
        check_portal_site(actor, site)
    else:
        require_staff(actor)
        if channel not in Channel.values:
            raise ValidationError({"channel": "Choose how the ticket arrived."})
        if first_entry_kind not in (EntryKind.REPLY, EntryKind.NOTE):
            raise ValidationError({"first_entry_kind": "Choose a reply or a note."})
    # The assignee's rows first, before the category (hold_intake_assignee).
    held = held_assignee
    if held is None:
        held = hold_intake_assignee(team=team, assignee=assignee, category=category)
    elif assignee is None or held.user_id != assignee.pk:
        raise ValueError("held_assignee is the reading of this request's assignee.")
    # Routing, the default priority and the complaint flag come from the category as it stands
    # at write time, never from the caller's copy.
    category = _check_category(category, portal=portal, drawn_terms=drawn_terms)
    if assistant_connection_id is not None and (
        category.is_restricted or category.preset == "privacy"
    ):
        raise PermissionDenied
    if category.preset == "privacy":
        from privacy.permissions import lock_worker

        lock_worker(actor)
    explicit_team = team is not None or assignee is not None
    if not portal and client and not staff_clients(actor).filter(pk=client.pk).exists():
        raise ValidationError({"client": "Choose an available organization."})
    country = _intake_country(client, site, contact, country)
    hold_locations()
    if explicit_team and locations_enabled():
        raise ValidationError(
            "Teams are now assigned automatically. Review the ticket and try again."
        )
    region = region_for_country(country)
    team, assignee = _team_and_assignee(team, held, category)
    if priority is not None and priority not in Priority.values:
        raise ValidationError({"priority": "Choose a priority."})
    if follow_up_of is not None:
        # Scope first, so the checks below say nothing about a request the caller cannot read.
        scope = portal_requests(actor) if portal else staff_requests(actor)
        if not scope.filter(pk=follow_up_of.pk).exists():
            raise PermissionDenied("That ticket is not available to follow up.")
        if follow_up_of.status != Status.CLOSED:
            raise ValidationError({"follow_up_of": "Only a closed ticket takes a follow-up."})
        if follow_up_of.client_id != (client.pk if client else None):
            raise ValidationError({"follow_up_of": "A follow-up stays with the organization."})
    creator = _creator_after_locks(actor, portal=portal, site=site)
    if not portal and client and not staff_clients(creator).filter(pk=client.pk).exists():
        raise ValidationError({"client": "Choose an available organization."})
    request = ServiceRequest(
        client=client,
        site=site,
        country=country,
        region=region,
        contact=contact,
        reported_by="" if portal else (reported_by or "").strip()[:160],
        channel=channel,
        category=category,
        subject=subject,
        priority=priority or category.default_priority,
        team=team,
        assignee=assignee,
        client_reference=(client_reference or "").strip()[:80],
        follow_up_of=follow_up_of,
        created_by=actor,
    )
    return _open_ticket(
        request,
        creator=creator,
        first_entry_kind=first_entry_kind,
        first_entry_body=first_entry_body,
        capacity=AuthorCapacity.CLIENT if portal else AuthorCapacity.LABORATORY,
        explicit_team=explicit_team,
        on_created=on_created,
        assistant_connection_id=assistant_connection_id,
    )


def _open_ticket(
    request,
    *,
    creator,
    first_entry_kind,
    first_entry_body,
    capacity,
    explicit_team=False,
    on_created=None,
    assistant_connection_id=None,
):
    """Save authorized intake with its opening conversation, placement and clocks.
    Both callers have checked the channel and hold the directory, category and team rows."""
    actor = request.created_by
    assignee = request.assignee
    category = request.category
    request.subject = _text(request.subject, "subject", "A subject", 120)
    request.is_complaint = category.is_complaint
    request.save(force_insert=True)
    request.number = f"{NUMBER_PREFIX}{request.pk:06d}"
    request.save(update_fields=["number"])
    _remember_created(request)
    created = _event(
        request,
        actor,
        "created",
        capacity=capacity,
        channel=request.channel,
        team_id=request.team_id,
        country=request.country,
        region_id=request.region_id,
        laboratory_id=request.laboratory_id,
        assignee_id=request.assignee_id,
    )
    first = RequestEntry.objects.create(
        request=request,
        kind=first_entry_kind,
        author=actor,
        author_capacity=capacity,
        body=_text(first_entry_body, "first_entry_body", "The ticket's text"),
    )
    attribution = {}
    if assistant_connection_id is not None:
        attribution["assistant_connection_id"] = assistant_connection_id
    record_event(
        actor=actor,
        action="request.created",
        obj=request,
        after={
            **attribution,
            "number": request.number,
            "channel": request.channel,
            "category": category.key,
            "priority": request.priority,
            "team_id": request.team_id,
            "country": request.country,
            "region_id": request.region_id,
            "laboratory_id": request.laboratory_id,
            "assignee_id": request.assignee_id,
            "client_id": request.client_id,
            "site_id": request.site_id,
            "contact_id": request.contact_id,
            "is_complaint": request.is_complaint,
            "follow_up_of_id": request.follow_up_of_id,
        },
    )
    record_event(
        actor=actor, action="entry.added", obj=first, after={"kind": first.kind, **attribution}
    )
    if on_created is not None:
        on_created(request)
        if assistant_connection_id is not None and not hasattr(request, "filled_form"):
            raise PermissionDenied
    rule_actions.route_new(request, actor=actor, explicit_team=explicit_team)
    if category.preset == "privacy" and not staff_requests(creator).filter(pk=request.pk).exists():
        raise ValidationError({"category": "You need access to this privacy ticket after routing."})
    if on_created is not None:
        from approvals import workflow
        from ticket_tasks import services as tasks

        tasks.start(request, actor)
        workflow.start(request, actor)
    clock_hooks.request_created(request)
    for entry in (created, first):
        clock_hooks.entry_added(request, entry)
        notifications.entry_added(request, entry)
    if assignee is not None and assignee != actor:
        notifications.assigned(request, assignee=assignee, actor=actor)
    if assistant_connection_id is not None:
        # Routing can move the ticket out of scope. Read the revision after all intake hooks.
        try:
            request.revision = (
                assistant_requests(creator).values_list("revision", flat=True).get(pk=request.pk)
            )
        except ServiceRequest.DoesNotExist:
            raise PermissionDenied from None
    ticket_webhooks.opened(request)
    return (request, first) if assistant_connection_id is not None else request


def _locked_request(actor, request_id, *, portal):
    scope = portal_requests(actor) if portal else staff_requests(actor)
    return locked_in_scope(scope, request_id)


def _set_status(request, actor, new, capacity):
    old = request.status
    if new == old:
        return None
    request.status = new
    if old == Status.RESOLVED:
        request.resolved_at = None
    _event(request, actor, "status_changed", capacity=capacity, old=old, new=new)
    record_event(
        actor=actor,
        action="request.status_changed",
        obj=request,
        before={"status": old},
        after={"status": new},
    )
    return old


def _write_entry(request, actor, kind, capacity, body, *, assistant_connection_id=None, **fields):
    """Append to a ticket held and authorized by the reply or decision service."""
    entry = RequestEntry.objects.create(
        request=request,
        kind=kind,
        author=actor,
        author_capacity=capacity,
        body=body,
        **fields,
    )
    after = {"kind": kind}
    if assistant_connection_id is not None:
        after["assistant_connection_id"] = assistant_connection_id
    record_event(actor=actor, action="entry.added", obj=entry, after=after)
    return entry


@acting_change
def add_entry(
    *,
    actor,
    request,
    kind,
    body,
    expected_revision,
    contact=None,
    new_status=None,
    work_time=None,
    mention_ids=(),
    assistant_connection_id=None,
    handover=False,
):
    """Add a reply, note or logged contact to `request` and return the entry.

    `contact` (kind "contact") holds direction, channel, with_whom and outcome. Staff may set
    `new_status` to Open or one of the waiting statuses in the same change. A client portal
    account always adds a reply; it reopens a request that waits on the client or is resolved,
    and cannot write on a closed one. Staff cannot reply or log a contact on a closed request.
    Optional staff time and internal note mentions share this entry's transaction and revision.
    A connected assistant may only add an internal note or a client reply that keeps the status.
    Staff can flag an internal note on an open or waiting ticket for the incoming shift.
    """
    portal = is_portal_account(actor)
    if not portal:
        require_staff(actor)
    request = _locked_request(actor, request.pk, portal=portal)
    if assistant_connection_id is not None:
        actor = settle_assistant(actor, request)
        if (
            kind != (EntryKind.REPLY if portal else EntryKind.NOTE)
            or new_status is not None
            or contact is not None
            or work_time is not None
            or mention_ids
            or handover
        ):
            raise PermissionDenied
    elif portal:
        settle_portal(actor, request)
        if work_time is not None or mention_ids or handover:
            raise PermissionDenied("A client account can only reply.")
    else:
        actor = settle(
            actor, request, hold_category=work_time is not None or bool(mention_ids) or handover
        )
    if request.revision != expected_revision:
        raise ValidationError(STALE, code="stale")
    fields = {}
    if portal:
        if kind != EntryKind.REPLY or new_status is not None or contact is not None:
            raise PermissionDenied("A client account can only reply.")
        return _client_reply(request, actor, body, assistant_connection_id=assistant_connection_id)
    else:
        if kind not in (EntryKind.REPLY, EntryKind.NOTE, EntryKind.CONTACT):
            raise ValidationError({"kind": "Choose a reply, a note or a logged contact."})
        if handover and (kind != EntryKind.NOTE or request.status not in ENTRY_STATUSES):
            raise ValidationError("Flag a shift handover on a note on an open or waiting ticket.")
        if request.status == Status.CLOSED and kind != EntryKind.NOTE:
            raise ValidationError("This ticket is closed. Only internal notes can be added.")
        if request.status == Status.CLOSED and new_status is not None:
            raise ValidationError(
                {"new_status": "A closed ticket keeps its status; add the note without one."}
            )
        if new_status is not None and new_status not in ENTRY_STATUSES:
            raise ValidationError({"new_status": "Resolve or close the ticket on its own."})
        if new_status is not None and request.status == Status.RESOLVED:
            raise ValidationError(
                {"new_status": "Reopen a resolved ticket with Status, giving the reason."}
            )
        if kind == EntryKind.CONTACT:
            fields = _contact_fields(contact)
        elif contact is not None:
            raise ValidationError({"kind": "Contact details belong to a logged contact."})
    if mention_ids and kind != EntryKind.NOTE:
        raise ValidationError({"mentions": "Mention colleagues only on an internal note."})
    entry = _append_entry(
        request,
        actor,
        kind,
        AuthorCapacity.LABORATORY,
        body,
        new_status,
        work_time=work_time,
        assistant_connection_id=assistant_connection_id,
        **fields,
    )
    if mention_ids:
        from .following import _record_mentions

        _record_mentions(actor, request, entry, mention_ids)
    if handover:
        ShiftHandover.objects.create(entry=entry)
        record_event(
            actor=actor,
            action="request.handover_flagged",
            obj=request,
            after={"entry_id": entry.pk},
        )
    return entry


@acting_change
def acknowledge_handover(*, actor, request_id, entry_id, expected_revision):
    """Acknowledge a pending note as another member of the ticket's current team."""
    request, actor = locked_staff_request(actor, request_id, hold_category=True)
    if not request.team.memberships.filter(user=actor).exists():
        raise PermissionDenied("Only a member of the ticket's team can acknowledge a handover.")
    handover = ShiftHandover.objects.select_related("entry").get(
        entry_id=entry_id, entry__request=request
    )
    if handover.entry.author_id == actor.pk:
        raise PermissionDenied("Another team member must acknowledge your handover.")
    if request.revision != expected_revision:
        raise ValidationError(STALE, code="stale")
    if (
        request.status not in ENTRY_STATUSES
        or ShiftHandoverEnd.objects.filter(handover=handover).exists()
    ):
        raise ValidationError("This handover is no longer pending.")
    _end_handover(request, actor, handover, HandoverOutcome.ACKNOWLEDGED)
    _save(request)
    return request


def _end_handover(request, actor, handover, outcome):
    ShiftHandoverEnd.objects.create(handover=handover, actor=actor, outcome=outcome)
    record_event(
        actor=actor,
        action=f"request.handover_{outcome}",
        obj=request,
        after={"entry_id": handover.entry_id},
    )


def _client_reply(request, actor, body, *, assistant_connection_id=None):
    """A portal or email reply to a locked ticket in this client's scope."""
    if request.status == Status.CLOSED:
        raise ValidationError("This ticket is closed. Open a follow-up ticket instead.")
    new_status = Status.OPEN if request.status in REOPENED_BY_CLIENT else None
    if new_status and assistant_connection_id is not None:
        raise ValidationError("Reply in the portal to reopen this ticket.", code="would_reopen")
    return _append_entry(
        request,
        actor,
        EntryKind.REPLY,
        AuthorCapacity.CLIENT,
        body,
        new_status,
        assistant_connection_id=assistant_connection_id,
    )


def _append_entry(request, actor, kind, capacity, body, new_status, *, work_time=None, **fields):
    body = _text(body, "body", "The text")
    events = [Event.CLIENT_REPLY] if capacity == AuthorCapacity.CLIENT else []
    if new_status is not None and new_status != request.status:
        events.append(Event.STATUS)
    pending = rule_actions.before_change(request, events) if events else None
    entry = _write_entry(request, actor, kind, capacity, body, **fields)
    if work_time is not None:
        from work_time.services import record_with_entry

        record_with_entry(actor=actor, ticket=request, entry=entry, **work_time)
    old_status = _set_status(request, actor, new_status, capacity) if new_status else None
    _save(request)
    clock_hooks.entry_added(request, entry)
    if old_status is not None:
        clock_hooks.request_changed(request, previous={"status": old_status})
    if events:
        previous_priority = request.priority
        rule_actions.after_change(request=request, actor=actor, pending=pending, events=events)
        if capacity == AuthorCapacity.LABORATORY and request.priority != previous_priority:
            # A reply meets an existing first response before the priority changes.
            # If only the new priority has a target, meet that new clock as well.
            clock_hooks.entry_added(request, entry)
    if old_status is not None:
        notifications.status_changed(request, old=old_status, new=request.status, actor=actor)
        ticket_webhooks.status_changed(request)
    notifications.entry_added(request, entry)
    return entry


def _reason(reason, required=True):
    reason = (reason or "").strip()
    if required and not reason:
        raise ValidationError({"reason": "A reason is required."})
    return reason


def current_staff(actor):
    """The acting staff account as it stands now, read after the change's locks: an account
    deactivated, moved to the portal or left without a staff role while its request waited is
    refused. Role checks made afterwards use this reading."""
    from accounts.models import User
    from accounts.roles import ROLES, has_role

    current = User.objects.filter(pk=actor.pk, is_active=True, client__isnull=True).first()
    if current is None or not has_role(current, *ROLES):
        raise PermissionDenied("Your account no longer has a staff role.")
    return current


def settle(actor, request, *, hold_category=False):
    """After a staff change's last lock: the actor read again (current_staff) and `request` still
    one that reading may open (a team membership or a role can end without the ticket's lock).
    Returns the fresh reading; role checks made afterwards use it."""
    if hold_category:
        # Time records require ordinary access through commit, including a category
        # that an administrator may restrict independently of the ticket lock.
        share_lock(RequestCategory, [request.category_id])
    current = current_staff(actor)
    if not staff_requests(current).filter(pk=request.pk).exists():
        raise ServiceRequest.DoesNotExist("No such ticket.")
    return current


def settle_portal(actor, request):
    """For a client portal account after the ticket's lock: the account read again (active, of a
    client organization) and `request` still in its portal scope (a site grant or the ticket's
    restriction can change without the ticket's lock)."""
    from accounts.models import User

    current = User.objects.filter(pk=actor.pk, is_active=True, client__isnull=False).first()
    if current is None or not portal_requests(current).filter(pk=request.pk).exists():
        raise ServiceRequest.DoesNotExist("No such ticket.")
    return current


def assistant_requests(actor):
    """Ordinary ticket scope, narrowed for both changes and retries through an assistant."""
    if is_system_account(actor):
        raise PermissionDenied
    if is_portal_account(actor):
        scope = portal_requests(actor).filter(raised_by(actor))
        if current_access(actor) is None:
            return scope.none()
    else:
        scope = staff_requests(actor)
    return scope.filter(category__is_restricted=False)


def settle_assistant(actor, request):
    """The caller holds the actor and ticket. A category can change independently of both."""
    share_lock(RequestCategory, [request.category_id])
    current = settle_portal(actor, request) if is_portal_account(actor) else current_staff(actor)
    if not assistant_requests(current).filter(pk=request.pk).exists():
        raise ServiceRequest.DoesNotExist("No such ticket.")
    return current


def _staff_request(actor, request, expected_revision, *, assistant=False):
    """The request locked for a staff change, after the revision check and a fresh check that
    the actor is still an active staff account who may open it."""
    require_staff(actor)
    locked = _locked_request(actor, request.pk, portal=False)
    if assistant:
        settle_assistant(actor, locked)
    else:
        settle(actor, locked)
    if expected_revision is None or locked.revision != expected_revision:
        raise ValidationError(STALE, code="stale")
    return locked


def locked_staff_request(actor, request_id, *, hold_category=False):
    """For another app's change to a ticket: the ticket locked (selectors.locked_in_scope) and
    the acting account read again after the lock (settle), as the ticket services do. Returns
    (request, current); every check of what the actor may do after the lock uses `current`."""
    require_staff(actor)
    request = locked_in_scope(staff_requests(actor), request_id)
    return request, settle(actor, request, hold_category=hold_category)


def _save(request):
    request.revision += 1
    request.save()


def record_related_event(*, actor, request, action, reason="", **data):
    """Record a related change on a locked, authorized ticket and advance its revision.
    The timeline takes ids and codes only. Keep any reason in the attributed audit event."""
    if not connection.in_atomic_block:
        raise RuntimeError("Related events share the caller's transaction.")
    _event(request, actor, action, **data)
    record_event(
        actor=actor, action=f"request.{action}", obj=request, after=dict(data), reason=reason
    )
    _save(request)


def _visible_request(actor, request):
    """`request` as `actor` may read it now, without a lock, or DoesNotExist (the same answer as
    _locked_request). Checked before an assignment locks a person's rows, so someone who may not
    open the ticket holds nobody's rows; the decision is still the one taken under the ticket's
    lock."""
    require_staff(actor)
    found = staff_requests(actor).filter(pk=request.pk).first()
    if found is None:
        raise ServiceRequest.DoesNotExist("No such ticket.")
    return found


@acting_change
def correct_country(*, actor, request, expected_revision, country, reason):
    """Correct the recorded country and snapshot its region again, without moving the work."""
    request = _staff_request(actor, request, expected_revision)
    hold_locations()
    actor = settle(actor, request)
    if not locations_enabled():
        raise PermissionDenied("Country corrections are not enabled.")
    if request.status == Status.CLOSED:
        raise ValidationError("A closed ticket cannot change.")
    reason = _reason(reason)
    country = _country(country)
    if request.country == country:
        raise ValidationError({"country": "Choose a different country."})
    before = {"country": request.country, "region_id": request.region_id}
    request.country = country
    request.region = region_for_country(country)
    after = {"country": request.country, "region_id": request.region_id}
    _event(
        request,
        actor,
        "country_corrected",
        old_country=before["country"],
        old_region_id=before["region_id"],
        **after,
    )
    record_event(
        actor=actor,
        action="request.country_corrected",
        obj=request,
        before=before,
        after=after,
        reason=reason,
    )
    _save(request)
    return request


def transfer_laboratory(*, request, actor, team, reason, initial=False):
    """Apply a team change to a locked ticket, before setting its new team.

    The caller holds the locations and destination team, authorizes the move and saves
    the ticket. Initial routing has no previous placement. A change of assignee within
    one team keeps the ticket's laboratory even if the team itself has moved since.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("A transfer shares the assignment transaction.")
    if initial:
        request.laboratory_id = team.laboratory_id
        return
    if request.team_id == team.pk or request.laboratory_id == team.laboratory_id:
        return
    reason = _reason(reason)
    before = {"laboratory_id": request.laboratory_id, "laboratory_name": request.laboratory.name}
    request.laboratory = team.laboratory
    after = {"laboratory_id": request.laboratory_id, "laboratory_name": request.laboratory.name}
    clock_hooks.laboratory_transferred(request, before=before, after=after)
    _event(
        request,
        actor,
        "laboratory_transferred",
        old_laboratory_id=before["laboratory_id"],
        laboratory_id=request.laboratory_id,
    )
    record_event(
        actor=actor,
        action="request.laboratory_transferred",
        obj=request,
        before=before,
        after=after,
        reason=reason,
    )


def placement_runs(requests):
    """The terminal placement for each already scoped ticket, even after a rule retires."""
    return RuleRun.objects.filter(
        request__in=requests, event=Event.CREATED, rule__placement=True, outcome=Outcome.APPLIED
    )


def _assign(requests, actor, team, held, reason, *, assistant_connection_id=None):
    """Assign one or more locked tickets to the same team and optional person.

    Lock the team once, after the tickets and before reading the rules, in the same order
    for individual and bulk changes. Return each assignment's own event, even if a
    subsequent rule records a second assignment.
    """
    if any(request.status == Status.CLOSED for request in requests):
        raise ValidationError("A closed ticket cannot be reassigned.")
    hold_locations()
    try:
        team = _current_team(team)
        assignee = _eligible_assignee(held, team) if held is not None else None
    except ValidationError:
        # Recheck the whole selection before reporting a problem with the choice.
        for request in requests:
            settle(actor, request)
        raise
    assignee_id = assignee.pk if assignee else None
    moving = [request for request in requests if request.team_id != team.pk]
    placements = dict(placement_runs(moving).values_list("request_id", "revision_id"))
    changed = []
    for request in requests:
        current = settle(actor, request)  # the team's lock came after the ticket's
        if team.pk != request.team_id or assignee_id != request.assignee_id:
            placement_id = placements.get(request.pk)
            _check_transfer(request, current, team, assignee, placement_id)
            if placement_id:
                _reason(reason)
            changed.append(request)
    if not changed:
        return []
    revisions = published([Event.ASSIGNED])
    return [
        _save_assignment(
            request,
            actor,
            reason,
            revisions,
            team=team,
            assignee=assignee,
            placement_id=placements.get(request.pk),
            assistant_connection_id=assistant_connection_id,
        )
        for request in changed
    ]


def _check_transfer(request, current, team, assignee, placement_id):
    """Authorize each destination before saving any member of the batch."""
    if assignee:
        _check_privacy_assignee(request.category, assignee)
    if team.pk == request.team_id and assignee and request.laboratory_id != team.laboratory_id:
        # The team's own laboratory may have changed since intake. Membership then
        # does not by itself give the assignee access to this ticket's laboratory.
        if not try_hold_access([assignee.pk]):
            raise ValidationError({"assignee": "This person's access is changing. Try again."})
        if not may_read_location(assignee, request.region_id, request.laboratory_id):
            raise ValidationError({"assignee": "Choose a person who can read this ticket."})
    if placement_id:
        if not may_transfer(current, request):
            raise PermissionDenied(
                "Only a supervisor or current team lead can make a placement exception."
            )
    elif team.pk != request.team_id and request.laboratory_id != team.laboratory_id:
        if not may_transfer(current, request):
            raise PermissionDenied(
                "Only a supervisor or current team lead can transfer work between laboratories."
            )


def _save_assignment(
    request,
    actor,
    reason,
    revisions,
    *,
    team=None,
    assignee=None,
    placement_id=None,
    assistant_connection_id=None,
):
    """Record an authorized assignment or release. A release keeps the current team."""
    events = [Event.ASSIGNED]
    pending = rule_actions.before_change(request, events, revisions=revisions)
    old_team_id, old_assignee_id = request.team_id, request.assignee_id
    old_lab_id = request.laboratory_id
    if team is not None:
        transfer_laboratory(request=request, actor=actor, team=team, reason=reason)
        request.team = team
    request.assignee = assignee
    after = {"team_id": request.team_id, "assignee_id": request.assignee_id}
    if placement_id:
        after["placement_revision_id"] = placement_id
    if assistant_connection_id is not None:
        after["assistant_connection_id"] = assistant_connection_id
    entry = _event(
        request,
        actor,
        "assigned",
        **after,
        old_team_id=old_team_id,
        old_assignee_id=old_assignee_id,
    )
    record_event(
        actor=actor,
        action="request.assigned",
        obj=request,
        before={"team_id": old_team_id, "assignee_id": old_assignee_id},
        after=after,
        reason=reason,
    )
    _save(request)
    rule_actions.after_change(
        request=request,
        actor=actor,
        pending=pending,
        events=events,
        keep_team=bool(placement_id) or request.laboratory_id != old_lab_id,
    )
    # Access to a restricted ticket follows the saved team. A rule moving the ticket
    # again may also have cleared the assignment before it could take effect.
    if (request.team_id, request.assignee_id) != (old_team_id, old_assignee_id):
        notifications.followers_changed(request, actor.pk, "follow_assignment")
    if request.assignee_id and request.assignee_id != old_assignee_id and assignee != actor:
        notifications.assigned(request, assignee=assignee, actor=actor)
    return entry


@acting_change
def assign(*, actor, request, expected_revision, team, assignee=None, reason=""):
    """Give the request to `team` and optionally to one of its active members."""
    _visible_request(actor, request)
    held = _hold_assignment(team, assignee)  # before the ticket's lock (_hold_assignment)
    request = _staff_request(actor, request, expected_revision)
    if not _assign([request], actor, team, held, _reason(reason, required=False)):
        raise ValidationError("Choose another team or person.")
    return request


@acting_change
def take(*, actor, request, expected_revision, assistant_connection_id=None):
    """Assign to the acting team member. Also return the event for an assistant receipt."""
    # The team is read before the ticket's lock, so that the actor's membership of it is locked
    # first (_hold_assignment). A move to another team advances the revision, so a ticket that
    # moved after this reading is refused below as changed.
    team = Team(pk=_visible_request(actor, request).team_id)
    held = _hold_assignment(team, actor)
    request = _staff_request(
        actor, request, expected_revision, assistant=assistant_connection_id is not None
    )
    if request.team_id != team.pk:
        raise ValidationError(STALE, code="stale")
    if not (held.member and held.account is not None and held.account.is_active):
        raise ValidationError(
            f"Only members of {request.team} can take it. Move it to one of your teams first."
        )
    entries = _assign(
        [request], actor, request.team, held, "", assistant_connection_id=assistant_connection_id
    )
    if not entries:
        raise ValidationError("This ticket is already yours.")
    if assistant_connection_id is not None:
        return request, entries[0]
    return request


def _change_status(
    request,
    actor,
    new,
    *,
    summary="",
    reason="",
    event_data=None,
    revisions=None,
    duplicate_of=None,
):
    """Move a locked request to status `new` under the life-cycle rules.
    `event_data` (ids and codes only) is added to the timeline event."""
    old = request.status
    if new not in Status.values:
        raise ValidationError({"status": "Choose a status."})
    if new == old:
        raise ValidationError({"status": "The ticket already has this status."})
    if old == Status.CLOSED:
        raise ValidationError("A closed ticket cannot change. Open a new ticket instead.")
    if new == Status.CLOSED:
        if old != Status.RESOLVED and duplicate_of is None:
            raise ValidationError({"status": "Resolve the ticket before closing it."})
        review = getattr(request, "complaint_review", None)
        if request.is_complaint and not (review and review.is_reviewed):
            raise ValidationError("This complaint closes only after a supervisor has reviewed it.")
        if request.is_complaint and not review_counts(request, review):
            raise ValidationError(
                "The complaint's reviewer has been assigned this ticket or has recorded its "
                "decision, so the review does not count. A new review by another supervisor is "
                "needed before closing."
            )
    if old == Status.RESOLVED and new != Status.CLOSED:
        reason = _reason(reason)  # a reopen
    # Closing an unresolved duplicate includes resolution. Run its checks once,
    # without publishing an intermediate status or a second round of notices.
    resolving = new == Status.RESOLVED or (duplicate_of is not None and old != Status.RESOLVED)
    if resolving:
        from approvals import workflow
        from ticket_tasks import services as tasks
        from work_time import services as time_worked

        summary = _text(summary, "summary", "A resolution summary")
        workflow.ensure_resolvable(request)
        tasks.ensure_resolvable(request)
        time_worked.ensure_resolvable(request)
    events = [Event.STATUS]
    pending = rule_actions.before_change(request, events, revisions=revisions)
    offer_rating = False
    if new == Status.RESOLVED and request.channel == Channel.PORTAL and request.client_id:
        from . import ratings

        offer_rating = ratings.hold_scope(request)
        actor = settle(actor, request)
    now = timezone.now()
    if resolving:
        request.resolution_summary = summary
        request.resolved_at = now
    if new == Status.CLOSED:
        request.closed_at = now
    elif new != Status.RESOLVED:
        request.resolved_at = None
    request.status = new
    after = {"status": new}
    if duplicate_of is not None:
        request.duplicate_of = duplicate_of
        after["duplicate_of_id"] = duplicate_of.pk
        event_data = {"duplicate": True}
    event = _event(request, actor, "status_changed", **(event_data or {}), old=old, new=new)
    record_event(
        actor=actor,
        action="request.status_changed",
        obj=request,
        before={"status": old},
        after=after,
        reason=(reason or "").strip(),
    )
    _save(request)
    if resolving:
        for handover in ShiftHandover.objects.filter(entry__request=request, ending__isnull=True):
            _end_handover(request, actor, handover, HandoverOutcome.CLEARED)
    if offer_rating:
        ratings.offer(request, event)
    if duplicate_of is not None:
        record_related_event(
            actor=actor,
            request=duplicate_of,
            action="duplicate_linked",
            duplicate_id=request.pk,
            reason=reason,
        )
    clock_hooks.request_changed(request, previous={"status": old})
    rule_actions.after_change(request=request, actor=actor, pending=pending, events=events)
    if duplicate_of is not None:
        notifications.duplicate_closed(request)
    notifications.status_changed(request, old=old, new=request.status, actor=actor)
    ticket_webhooks.status_changed(request)


@acting_change
def change_status(*, actor, request, expected_revision, status, summary="", reason=""):
    """Set the status. Resolved needs a summary; reopening a resolved request needs a reason;
    Closed only follows Resolved, and a complaint closes only after its review."""
    request = _staff_request(actor, request, expected_revision)
    _change_status(request, actor, status, summary=summary, reason=reason)
    return request


@acting_change
def update_properties(
    *,
    actor,
    request,
    expected_revision,
    priority,
    category,
    reason="",
    original_problem_reason=None,
):
    """Change priority and category. A complaint category makes the request a complaint; moving
    out of one never unmarks it (a supervisor does that)."""
    request = _staff_request(actor, request, expected_revision)
    if request.status == Status.CLOSED:
        raise ValidationError("A closed ticket cannot change.")
    if priority not in Priority.values:
        raise ValidationError({"priority": "Choose a priority."})
    previous = {}
    events = []
    if priority != request.priority:
        previous["priority"] = request.priority
        events.append(Event.PRIORITY)
    if category.pk != request.category_id:
        category = _check_category(
            category,
            portal=False,
            hold_previous=request.category_id if request.problem_reason_id else None,
        )
        actor = settle(actor, request)  # the category lock came after the ticket's
        if "privacy" in (request.category.preset, category.preset):
            raise ValidationError(
                {"category": "Tickets cannot move into or out of a privacy category."}
            )
        previous["category_id"] = request.category_id
        events.append(Event.CATEGORY)
    if not previous:
        raise ValidationError("Change the priority or the category before saving.")
    pending = rule_actions.before_change(request, events)
    request.priority = priority
    if Event.CATEGORY in events:
        if request.problem_reason_id:
            from .problem_reasons.services import _apply_locked

            _apply_locked(request, actor, None, reason, original_problem_reason)
        request.category = category
        if category.is_complaint and not request.is_complaint:
            request.is_complaint = True
            _event(request, actor, "complaint_marked", by_category=True)
    after = {"priority": request.priority, "category_id": request.category_id}
    _event(request, actor, "updated", fields=sorted(previous), **after)
    record_event(
        actor=actor,
        action="request.updated",
        obj=request,
        before=previous,
        after={name: after[name] for name in previous},
        reason=_reason(reason, required=False),
    )
    _save(request)
    rule_actions.after_change(
        request=request, actor=actor, pending=pending, events=events, clock_pending=True
    )
    # Never apply an intermediate target. A shorter one can permanently mark the
    # clock missed, and changing its due time would start another breach notice.
    if request.priority != priority:
        previous.setdefault("priority", priority)
    if previous.get("priority") == request.priority:
        del previous["priority"]
    if previous:
        clock_hooks.request_changed(request, previous=previous)
    return request


@acting_change
def set_complaint(*, actor, request, expected_revision, is_complaint, reason):
    """Mark a request as a complaint (any staff role) or unmark it (supervisor only)."""
    request = _staff_request(actor, request, expected_revision)
    reason = _reason(reason)
    if bool(is_complaint) == request.is_complaint:
        raise ValidationError("Nothing to change.")
    if not is_complaint and not is_supervisor(actor):
        raise PermissionDenied("Only a supervisor can unmark a complaint.")
    if request.status == Status.CLOSED:
        raise ValidationError("A closed ticket cannot change.")
    request.is_complaint = bool(is_complaint)
    action = "complaint_marked" if is_complaint else "complaint_unmarked"
    _event(request, actor, action)
    record_event(
        actor=actor,
        action=f"request.{action}",
        obj=request,
        before={"is_complaint": not request.is_complaint},
        after={"is_complaint": request.is_complaint},
        reason=reason,
    )
    _save(request)
    return request


def former_assignee_ids(request):
    """Everyone who has been the request's assignee, from its timeline (creation and every
    assignment), plus the current one."""
    ids = {request.assignee_id} if request.assignee_id else set()
    for data in request.entries.filter(
        kind=EntryKind.EVENT, event_action__in=("created", "assigned")
    ).values_list("event_data", flat=True):
        if data.get("assignee_id"):
            ids.add(data["assignee_id"])
    return ids


def decision_author_ids(request, review=None):
    """Everyone who has recorded or revised the complaint's investigation decision, from the
    timeline (every complaint_decided event), plus the stored author."""
    ids = set(
        request.entries.filter(kind=EntryKind.EVENT, event_action="complaint_decided").values_list(
            "author_id", flat=True
        )
    )
    if review is not None and review.decided_by_id:
        ids.add(review.decided_by_id)
    return ids


def review_counts(request, review):
    """Whether a recorded review still makes the complaint closable: its reviewer must never
    have been the request's assignee, also after the review, nor
    have recorded or revised the decision, also in a review stored before that rule."""
    return bool(
        review is not None
        and review.is_reviewed
        and review.reviewed_by_id not in former_assignee_ids(request)
        and review.reviewed_by_id not in decision_author_ids(request, review)
    )


def review_refusal(user, request, review, counts=None):
    """Why `user` may not review this complaint now, or "" when they may. Independence is per
    account: anyone who ever recorded or revised the decision, and anyone who has ever been the
    request's assignee, is refused. `counts` is review_counts(request, review) when the caller
    has already decided it, so one page shows one decision."""
    if not is_supervisor(user):
        return "Only a supervisor reviews a complaint."
    if review is None or not review.decision:
        return "Record the investigation decision first."
    if review_counts(request, review) if counts is None else counts:
        return "This complaint has been reviewed."
    if user.pk in decision_author_ids(request, review):
        return "You recorded the decision, so another supervisor must review it."
    if user.pk in former_assignee_ids(request):
        return "You have been assigned this ticket, so another supervisor must review it."
    return ""


def _complaint_record(request, actor):
    """(record, actor): the complaint record locked and the actor read again after that lock,
    once it is checked that they record the complaint and the record can still change."""
    if not request.is_complaint:
        raise ValidationError("This ticket is not a complaint.")
    if not (actor.pk == request.assignee_id or is_supervisor(actor)):
        raise PermissionDenied("The assignee or a supervisor records the complaint.")
    review, _ = ComplaintReview.objects.select_for_update().get_or_create(request=request)
    actor = settle(actor, request)
    if not (actor.pk == request.assignee_id or is_supervisor(actor)):
        raise PermissionDenied("The assignee or a supervisor records the complaint.")
    if review_counts(request, review):
        raise ValidationError("This complaint has been reviewed; its record no longer changes.")
    return review, actor


@acting_change
def decide_complaint(*, actor, request, expected_revision, decision, rationale):
    """Record (or revise, before the review) the investigation decision and its rationale."""
    request = _staff_request(actor, request, expected_revision)
    review, actor = _complaint_record(request, actor)
    if decision not in ComplaintDecision.values:
        raise ValidationError({"decision": "Choose whether to investigate."})
    before = snapshot(review)
    review.decision = decision
    review.rationale = _text(rationale, "rationale", "The rationale")
    review.decided_by, review.decided_at = actor, timezone.now()
    review.revision += 1
    review.save()
    _event(request, actor, "complaint_decided", decision=decision)
    record_event(
        actor=actor, action="complaint.decided", obj=review, before=before, after=snapshot(review)
    )
    _save(request)
    return review


COMPLAINT_FIELDS = (
    "findings",
    "corrective_action_reference",
    "outcome_communicated_on",
    "outcome_communicated_how",
)


@acting_change
def update_complaint(*, actor, request, expected_revision, **data):
    """Record findings and actions, the corrective action reference and how the outcome was
    communicated."""
    request = _staff_request(actor, request, expected_revision)
    review, actor = _complaint_record(request, actor)
    if (
        "corrective_action_reference" in data
        and (data["corrective_action_reference"] or "").strip()
        != review.corrective_action_reference
        and request.nonconformances_opened.exists()
    ):
        raise ValidationError(
            {
                "corrective_action_reference": "This complaint's nonconformance takes the place "
                "of a reference; the reference recorded earlier stays as it is."
            }
        )
    before = snapshot(review)
    for name in COMPLAINT_FIELDS:
        if name in data:
            value = data[name]
            setattr(review, name, value.strip() if isinstance(value, str) else value)
    if snapshot(review) == before:
        raise ValidationError("Change at least one detail before saving.")
    review.revision += 1
    review.save()
    _event(request, actor, "complaint_updated")
    record_event(
        actor=actor, action="complaint.updated", obj=review, before=before, after=snapshot(review)
    )
    _save(request)
    return review


@acting_change
def review_complaint(*, actor, request, expected_revision, note):
    """Approve the complaint record as an independent reviewer: a supervisor who did not record
    the decision and has never been the request's assignee."""
    request = _staff_request(actor, request, expected_revision)
    if not request.is_complaint:
        raise ValidationError("This ticket is not a complaint.")
    review = ComplaintReview.objects.select_for_update().filter(request=request).first()
    actor = settle(actor, request)
    if refusal := review_refusal(actor, request, review):
        raise PermissionDenied(refusal)
    previous_reviewer = review.reviewed_by_id  # set when an earlier review no longer counts
    previous_note = review.review_note
    review.review_note = _text(note, "note", "A review note")
    review.reviewed_by, review.reviewed_at = actor, timezone.now()
    review.revision += 1
    review.save()
    _event(request, actor, "complaint_reviewed")
    record_event(
        actor=actor,
        action="complaint.reviewed",
        obj=review,
        # A second review (the first no longer counts) replaces the record's note; the history
        # keeps each signed conclusion.
        before={"reviewed_by": previous_reviewer, "review_note": previous_note}
        if previous_reviewer
        else None,
        after={
            "reviewed_by": actor.pk,
            "decision": review.decision,
            "review_note": review.review_note,
        },
    )
    _save(request)
    return review


@acting_change
def withdraw_reply(*, actor, entry, reason, expected_revision):
    """Withdraw a reply from client view (supervisor, with a reason). Staff still see it.
    `expected_revision` is the request's revision the supervisor saw; a later change refuses."""
    if not is_supervisor(actor):
        raise PermissionDenied("Only a supervisor can withdraw a reply.")
    request = _staff_request(actor, entry.request, expected_revision)
    entry = RequestEntry.objects.select_for_update().get(pk=entry.pk, request=request)
    if not is_supervisor(settle(actor, request)):
        raise PermissionDenied("Only a supervisor can withdraw a reply.")
    if entry.kind != EntryKind.REPLY:
        raise ValidationError("Only a reply can be withdrawn from client view.")
    if entry.withdrawn_at is not None:
        raise ValidationError("This reply has already been withdrawn.")
    entry.withdrawn_at, entry.withdrawn_by = timezone.now(), actor
    entry.withdrawal_reason = _reason(reason)
    entry.save(update_fields=["withdrawn_at", "withdrawn_by", "withdrawal_reason"])
    _event(request, actor, "reply_withdrawn", entry_id=entry.pk)
    record_event(
        actor=actor,
        action="entry.withdrawn",
        obj=entry,
        after={"withdrawn_by": actor.pk},
        reason=entry.withdrawal_reason,
    )
    _save(request)
    return entry


NOT_AVAILABLE = "Some selected tickets are not available to you."


def _bulk_selection(actor, selected):
    """`selected`, which maps each request id to the revision the operator saw in the list, as
    {id: revision}, once the actor is staff and may read every selected request now (read
    without a lock, so that nothing is locked for someone who may not; _bulk_requests decides
    again under the locks). Refused if a revision is missing or the selection is empty."""
    require_staff(actor)
    try:
        wanted = {int(pk): int(revision) for pk, revision in dict(selected).items()}
    except TypeError, ValueError:
        raise ValidationError("This list is out of date. Reload it and select again.") from None
    if not wanted:
        raise ValidationError("Select at least one ticket.")
    if staff_requests(actor).filter(pk__in=wanted).count() != len(wanted):
        raise PermissionDenied(NOT_AVAILABLE)
    return wanted


def _bulk_requests(actor, wanted, *, hold_categories=False, stale_message=None):
    """The requests of `wanted` (_bulk_selection), locked, in id order. Then, before anything about
    the tickets, the acting account is read again (current_staff: deactivated or left without a
    staff role while the request waited is refused), and the whole action is refused if any
    request is outside what that reading may read (a hidden or missing id is never acted on
    silently) or changed since the list was opened (named in the refusal). The rows are locked
    by id and the scope read afterwards, as for one ticket (selectors.locked_in_scope)."""
    found = list(
        ServiceRequest.objects.filter(pk__in=wanted).select_for_update(of=("self",)).order_by("pk")
    )
    if hold_categories:
        share_lock(RequestCategory, [ticket.category_id for ticket in found])
    current = current_staff(actor)
    if len(found) != len(wanted) or staff_requests(current).filter(pk__in=wanted).count() != len(
        wanted
    ):
        raise PermissionDenied(NOT_AVAILABLE)
    changed = [request.number for request in found if request.revision != wanted[request.pk]]
    if changed:
        raise ValidationError(
            stale_message
            or f"Changed since you opened the list: {', '.join(changed)}. Reload and select again."
        )
    return found


def can_mark_duplicate(request):
    """Base eligibility for a ticket already in ordinary staff scope."""
    return request.client_id is not None and request.status != Status.CLOSED


def validate_duplicate(request, continuing):
    """Check a pair in ordinary scope, both for review and again under lock."""
    if request.pk == continuing.pk:
        raise ValidationError("Choose a different ticket to continue.")
    if request.status == Status.CLOSED or continuing.status == Status.CLOSED:
        raise ValidationError(
            "A closed ticket cannot be marked as a duplicate or chosen to continue."
        )
    if request.client_id is None or request.client_id != continuing.client_id:
        raise ValidationError("Both tickets must belong to the same client organization.")
    # This invariant includes links outside the actor's scope. Never identify them.
    if request.duplicates.exists():
        raise ValidationError("This ticket cannot be marked as a duplicate.")


@acting_change
def mark_duplicate(*, actor, request, expected_revision, continuing, continuing_revision, reason):
    """Close a duplicate and record the link on both tickets in one change."""
    stale = "A ticket changed. Review both tickets again."
    if type(expected_revision) is not int or type(continuing_revision) is not int:
        raise ValidationError(stale)
    wanted = _bulk_selection(
        actor, {request.pk: expected_revision, continuing.pk: continuing_revision}
    )
    locked = _bulk_requests(actor, wanted, hold_categories=True, stale_message=stale)
    if is_system_account(actor):
        raise PermissionDenied
    tickets = {ticket.pk: ticket for ticket in locked}
    request, continuing = tickets[request.pk], tickets[continuing.pk]
    validate_duplicate(request, continuing)
    _change_status(
        request,
        actor,
        Status.CLOSED,
        summary="Closed as a duplicate.",
        reason=_reason(reason),
        duplicate_of=continuing,
    )
    return request


@acting_change
def bulk_assign(*, actor, selected, team, assignee=None, reason=""):
    """Assign several requests at once; each is audited. Requests already there are skipped.
    The person's rows are locked before the tickets (_hold_assignment)."""
    wanted = _bulk_selection(actor, selected)
    held = _hold_assignment(team, assignee)
    requests = _bulk_requests(actor, wanted)
    return len(_assign(requests, actor, team, held, _reason(reason, required=False)))


BULK_STATUSES = frozenset({Status.OPEN, Status.WAITING_CLIENT, Status.WAITING_THIRD_PARTY})


@acting_change
def bulk_status(*, actor, selected, status):
    """Set Open or a waiting status on several requests that are not resolved or closed."""
    if status not in BULK_STATUSES:
        raise ValidationError({"status": "Resolve and close tickets one at a time or with Close."})
    requests = _bulk_requests(actor, _bulk_selection(actor, selected))
    blocked = [r.number for r in requests if r.status in (Status.RESOLVED, Status.CLOSED)]
    if blocked:
        raise ValidationError(
            f"Resolved or closed tickets change status one at a time: {', '.join(blocked)}."
        )
    revisions = published([Event.STATUS])
    changed = 0
    for request in requests:
        if request.status != status:
            _change_status(request, actor, status, revisions=revisions)
            changed += 1
    return changed


@acting_change
def bulk_close(*, actor, selected):
    """Close several resolved requests. All or nothing: a request that is not resolved, or a
    complaint without its review, stops the whole action."""
    requests = _bulk_requests(actor, _bulk_selection(actor, selected))
    revisions = published([Event.STATUS])
    for request in requests:
        try:
            _change_status(request, actor, Status.CLOSED, revisions=revisions)
        except ValidationError as exc:
            raise ValidationError(f"{request.number}: {' '.join(exc.messages)}") from exc
    return len(requests)


def open_assignments(user, team=None):
    """Requests not closed that are assigned to `user` (in `team` when given): what
    release_assignments would return to the team queue."""
    queryset = ServiceRequest.objects.filter(assignee=user).exclude(status=Status.CLOSED)
    return queryset.filter(team=team) if team is not None else queryset


def release_assignments(*, actor, user, team=None, reason):
    """Return `user`'s requests that are not closed (in `team`, or every team) to their team's
    queue, with a timeline event and an audit event on each. Called inside the transaction that
    removes the membership or deactivates the account, so nobody
    stays the assignee of a team they left. Returns how many requests were released.

    The caller has already locked the person's row it changes (the membership or the account), so
    the person's rows come before the tickets, as in an assignment (_hold_assignment)."""
    if not connection.in_atomic_block:
        raise RuntimeError("Release assignments in the transaction that ends the membership.")
    requests = open_assignments(user, team).select_for_update(of=("self",)).order_by("pk")
    if not requests:
        return 0
    revisions = published([Event.ASSIGNED])
    for request in requests:
        _save_assignment(request, actor, reason, revisions)
    return len(requests)


def close_resolved_automatically(*, actor, request_id, now=None):
    """The scheduled job's close of one resolved request (desk.jobs.close_resolved_tickets).

    Decided from one reading taken under the locks of the change: the laboratory's period
    (jobs.models.JobSettings, locked so a change to it waits for this close and the close sees
    the period in force) and the request (locked, skipped when someone else holds it). The
    request closes only if it is still resolved and was resolved at least the period ago, under
    the same rules as closing by hand: a complaint closes only after its review counts.

    `actor` is the scheduled jobs' account (jobs.actor) and nothing else: the job acts for the
    laboratory, is started only from the server (manage.py run_scheduled_jobs) and reads every
    request, so no person's scope applies. Returns "closed", "not_due" or "busy"; raises
    ValidationError when a rule keeps the request open (a complaint awaiting its review).
    """
    from jobs.actor import system_account_id
    from jobs.models import JobSettings

    from .local_days import after_days

    if not connection.in_atomic_block:
        raise RuntimeError("Close a resolved ticket inside the job's transaction.")
    if not getattr(actor, "pk", None) or actor.pk != system_account_id():
        raise PermissionDenied("Only the scheduled jobs close tickets automatically.")
    now = now or timezone.now()
    settings_row = JobSettings.objects.select_for_update(no_key=True).filter(pk=1).first()
    days = settings_row.close_resolved_after_days if settings_row else None
    if not days:
        return "not_due"
    hold_locations()  # keep the ticket’s laboratory zone stable through the close
    request = (
        ServiceRequest.objects.select_for_update(of=("self",), skip_locked=True)
        .annotate(close_due=after_days("resolved_at", days))
        .filter(pk=request_id)
        .first()
    )
    if request is None:
        return "busy"
    if request.status != Status.RESOLVED or request.close_due > now:
        return "not_due"
    _change_status(
        request,
        actor,
        Status.CLOSED,
        reason=f"Closed automatically {days} day{'' if days == 1 else 's'} after it was resolved.",
        event_data={"automatic": True, "after_days": days},
    )
    return "closed"
