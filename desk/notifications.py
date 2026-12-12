"""Outbound notices about requests (requirement N1, docs/product.md "Notifications").

desk.services calls the hooks below inside its transaction, after its own writes. Each
hook adds to a batch held on the request instance, and the batch records one notice per person
in the outbox (jobs.outbox) in the same transaction: a rolled-back change records nothing, and
two hooks of one change (a reply that also sets "Waiting on client") make one notice per person.
Nothing is sent before commit. The outbox gives each notice its first attempt once the change
commits and the scheduled job retries one that could not be sent; a failed send is logged and
never undoes the change.

At every attempt the outbox asks `prepare_request_notice` whether the notice still applies, from
the request and the recipient as they are then (an account deactivated, access narrowed, the
request reassigned or moved), and a notice about a reply only while that reply is still
client-visible (desk.visibility). Choosing again is the same rule as choosing first.

Who is told:

- A client-visible staff reply, or a change to Waiting on client or Resolved: the portal account
  that raised the request and the portal accounts linked to the request's contact, each only
  while it can see the request (desk.portal_scope).
- A duplicate closure: the account that raised the closed request, if it can still read it.
- A request assigned to someone else: the new assignee.
- A client reply on an assigned request: the assignee.
- A client-visible reply or change of status or assignment: current followers.
- An internal note with explicit mentions: the named colleagues.
- A request past its first-response or resolution target (the scheduled job in
  service_levels.jobs): the assignee and the leads of the request's team, or, when it has neither,
  every member of the team (`breach_recipients`).

Staff can turn their own notices off (preference `notifications.email`); a client account
cannot, because the notice is how it learns of an answer.

What a notice says is an allow-list: `notice_context` returns the request number, a fixed phrase
for the event, the laboratory's name and a sign-in link that leads to the request after signing
in. Nothing else of the request, its entries, organization, site, contact, category, team or
links reaches a template. Separately, ticket_mail.outbound can address a recorded contact
and include the reply itself under the laboratory's category policy.
"""

import os
from urllib.parse import urlencode

from django.conf import settings
from django.db import connection, transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

OPT_OUT_KEY = "notifications.email"  # core.preferences: False turns a staff member's notices off
TOPIC = "desk.request"  # jobs.registry.NOTICE_TOPICS
BREACH_TOPIC = "desk.breach"

# Fixed phrases, one per event. The only event-specific text a notice carries.
PHRASES = {
    "reply": "The laboratory has replied to your ticket.",
    "waiting_client": "The laboratory is waiting for information from you on your ticket.",
    "resolved": "The laboratory has resolved your ticket.",
    "duplicate_closed": "Your ticket was closed as a duplicate. If you have access, you can see "
    "which ticket continues after signing in.",
    "assigned": "A ticket has been assigned to you.",
    "approval_asked": "A ticket needs your decision.",
    "approval_reminder": "A ticket is still waiting for your decision.",
    "approval_overdue": "A ticket is past its decision target.",
    "approval_approved": "Your request has been approved.",
    "approval_declined": "Your request has been declined.",
    "approval_waiting": "Your ticket is waiting for a decision.",
    "task_assigned": "You have a new task on a ticket.",
    "rule_matched": "A ticket rule asks you to review this ticket.",
    "client_reply": "The client has replied on a ticket assigned to you.",
    "follow_reply": "There is a new reply on a ticket you follow.",
    "follow_status": "The status changed on a ticket you follow.",
    "follow_assignment": "The assignment changed on a ticket you follow.",
    "mentioned": "A colleague mentioned you in an internal note on a ticket.",
    "first_response_breached": "A ticket has passed its first-response target.",
    "resolution_breached": "A ticket has passed its resolution target.",
    "pickup_missed": "A scheduled pickup is still pending after its window ended.",
    # desk.emergency: to supervisors and reviewers when someone starts emergency access.
    "emergency_access": "A member of staff used emergency access to the patient information on "
    "this ticket. Each use waits for a review by someone other than the person who used it.",
    "emergency_ticket": "A member of staff used emergency access to open this restricted ticket. "
    "Each use waits for a review by someone other than the person who used it.",
}
# When one change raises several client events, the client gets the most telling one.
CLIENT_PRECEDENCE = (
    "resolved",
    "waiting_client",
    "approval_approved",
    "approval_declined",
    "reply",
    "approval_waiting",
)
CLIENT_EVENTS = frozenset(CLIENT_PRECEDENCE)
FOLLOW_EVENTS = ("follow_reply", "follow_status", "follow_assignment")
# A breach notice's event, by the clock it is about (service_levels.models.RequestClock).
BREACH_EVENTS = {
    "first_response": "first_response_breached",
    "resolution": "resolution_breached",
}
# Why a person is told about a breach, kept on the notice and checked again at sending.
BREACH_ROLES = ("assignee", "lead", "member")
SUBJECT_TEMPLATE = "desk/email/notice_subject.txt"
BODY_TEMPLATE = "desk/email/notice_body.txt"


# Hooks (contract with desk.services) ---------------------------------------------------------


def entry_added(request, entry):
    """A reply, note, contact or event was added to `request`."""
    from .models import AuthorCapacity, EntryKind
    from .visibility import is_client_visible

    if entry.kind != EntryKind.REPLY or not is_client_visible(entry):
        return  # notes, logged contacts and events reach nobody
    if not connection.in_atomic_block:
        with transaction.atomic():
            return entry_added(request, entry)
    followers_changed(request, entry.author_id, "follow_reply", entry)
    if entry.recorded_capacity() == AuthorCapacity.LABORATORY:
        from ticket_mail import outbound

        portal_ids = [
            _notify(request, user, "reply", entry=entry)
            for user in client_recipients(request)
            if user.pk != entry.author_id
        ]
        outbound.record(request, entry, portal_ids)
    elif request.assignee_id is not None and request.assignee_id != entry.author_id:
        if staff_recipient(request.assignee, request):
            _notify(request, request.assignee, "client_reply", entry=entry)


def status_changed(request, *, old, new, actor):
    """`request` moved from status `old` to `new` (desk.models.Status values)."""
    from .models import Status

    followers_changed(request, actor.pk, "follow_status")
    event = {Status.WAITING_CLIENT: "waiting_client", Status.RESOLVED: "resolved"}.get(new)
    if event is None or actor.client_id is not None:
        return
    for user in client_recipients(request):
        _notify(request, user, event)


def duplicate_closed(request):
    """Only the creator receives the duplicate notice, even for a linked contact."""
    from accounts.models import User

    creator = User.objects.get(pk=request.created_by_id)
    if _duplicate_recipient(request, creator, portal=creator.client_id is not None):
        _notify(request, creator, "duplicate_closed")


def _duplicate_recipient(request, user, *, portal, roles=None):
    from jobs.actor import is_system_account

    from .models import Status
    from .portal_scope import portal_requests, raised_by

    if (
        request.status != Status.CLOSED
        or not request.duplicate_of_id
        or request.created_by_id != user.pk
    ):
        return False
    if portal:
        return (
            bool(user.email)
            and not is_system_account(user)
            and portal_requests(user).filter(raised_by(user), pk=request.pk).exists()
        )
    return staff_recipient(user, request, roles)


def followers_changed(request, actor_id, event, entry=None):
    """Include a subscription version, so an unfollow followed by a new follow ends old mail."""
    from .following import _followers

    for user in _followers(request, actor_id):
        _notify(request, user, event, entry)


def mentioned(request, user, entry):
    _notify(request, user, "mentioned", entry)


def approval_changed(request, event):
    """One portal result in the same batch as an optional client reply."""
    for user in client_recipients(request):
        _notify(request, user, event)


def assigned(request, *, assignee, actor):
    """`request` was assigned to `assignee` (a staff account) by `actor`."""
    if assignee is None or assignee.pk == actor.pk:
        return
    if staff_recipient(assignee, request):
        _notify(request, assignee, "assigned")


# Recipients ----------------------------------------------------------------------------------


def client_recipients(request):
    """Active portal accounts to tell about a staff reply or status change: the raiser and the
    accounts linked to the request's contact, each only if it can see the request now."""
    from accounts.models import User

    from .portal_scope import portal_requests

    if request.client_id is None:
        return []
    candidates = User.objects.filter(client_id=request.client_id, is_active=True).exclude(email="")
    # The raiser counts only for a request it raised through the portal (desk.portal_scope).
    if request.channel == "portal":
        linked = candidates.filter(pk=request.created_by_id)
    else:
        linked = candidates.none()
    if request.contact_id is not None:
        linked = linked | candidates.filter(
            portal_access__contact_id=request.contact_id,
            portal_access__client_id=request.client_id,  # a grant for another organization: none
        )
    return [
        user
        for user in linked.distinct().order_by("pk")
        if portal_requests(user).filter(pk=request.pk).exists()
    ]


# The advisory lock of a person's email notice setting (PostgreSQL's two-key form; the first key is
# this lock's own, as accounts.acting.ACCESS_GATE is the access gates'): the page that changes the
# setting takes it exclusively, and the breach job, which decides whom to tell from it, shared.
NOTICE_SETTING = 19556


def lock_notice_setting(user_id):
    """Before changing `user_id`'s email notice setting: take its lock exclusively until the
    transaction ends. It waits for a breach job deciding from the setting and nothing else (not
    the person's own changes under way, as the access gate would)."""
    from accounts.acting import INT4

    if not connection.in_atomic_block:
        raise RuntimeError("The notice setting lock is held for a transaction; open one first.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [NOTICE_SETTING, user_id % INT4])


def try_hold_notice_settings(user_ids):
    """For the breach job: hold these people's notice setting locks shared, in key order, without
    waiting, until the transaction ends. False at once when a change of one is under way (the job
    tries again at its next run); then a change started afterwards waits for the job."""
    from accounts.acting import INT4

    if not connection.in_atomic_block:
        raise RuntimeError("The notice setting locks are held for a transaction; open one first.")
    keys = sorted({pk % INT4 for pk in user_ids if pk is not None})
    with connection.cursor() as cursor:
        for key in keys:
            cursor.execute("SELECT pg_try_advisory_xact_lock_shared(%s, %s)", [NOTICE_SETTING, key])
            if not cursor.fetchone()[0]:
                return False
    return True


def wants_notices(user):
    """False when a staff member turned their own notices off."""
    from core.models import UserPreference

    return not UserPreference.objects.filter(user=user, key=OPT_OUT_KEY, value=False).exists()


def staff_recipient(user, request, roles=None):
    """Staff notices about a ticket, including those raised by a rule, share this check."""
    return wants_notices(user) and _staff_can_read(user, request, roles)


def _staff_can_read(user, request, roles=None):
    """Whether staff account `user` may read `request`: by staff_requests, with `roles` as the
    roles it decides from when the caller read and holds them (accounts.roles.held_roles)."""
    from django.core.exceptions import PermissionDenied

    from jobs.actor import is_system_account

    from .selectors import staff_requests

    if not user.is_active or user.client_id is not None or not user.email:
        return False
    if is_system_account(user):  # it does no work, even if someone gave it a role
        return False
    try:
        return staff_requests(user, roles=roles).filter(pk=request.pk).exists()
    except PermissionDenied:
        return False


# Content -------------------------------------------------------------------------------------


def base_url():
    """The deployment's public address, for links in notices: settings.PUBLIC_URL, else
    Render's RENDER_EXTERNAL_URL, else the first allowed host that is not local, over https."""
    configured = (getattr(settings, "PUBLIC_URL", "") or "").strip().rstrip("/")
    if configured:
        return configured
    render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    if render_url:
        return render_url
    for host in settings.ALLOWED_HOSTS:
        host = host.strip().lstrip(".")
        if host and host not in {"localhost", "127.0.0.1", "testserver", "*"}:
            return f"https://{host}"
    return "http://localhost:8000"


def request_path(number, request_id, *, portal):
    """Where the request opens after signing in. The number is the only request data used."""
    if portal:
        return reverse("portal:request-detail", args=[number])
    return reverse("desk:request-detail", args=[request_id])


def sign_in_url(path):
    """The sign-in page, then `path`. No token: the content needs a signed-in account."""
    return f"{base_url()}{reverse('account_login')}?{urlencode({'next': path})}"


def lab_name():
    from core.models import Lab

    return Lab.objects.filter(pk=1).values_list("name", flat=True).first() or "The laboratory"


def notice_context(*, number, event, url, laboratory):
    """The whole template context of a notice: the allow-list, and nothing else."""
    return {
        "number": number,
        "event_phrase": PHRASES[event],
        "lab_name": laboratory,
        "sign_in_url": url,
    }


def render_notice(context):
    """(subject, body) of one notice."""
    subject = " ".join(render_to_string(SUBJECT_TEMPLATE, context).split())
    body = render_to_string(BODY_TEMPLATE, context)
    return subject, body


def prepared(*, user, number, request_id, event, portal):
    """The outbox's Prepared notice: `event`'s allow-listed words for `user`'s current address."""
    from jobs.outbox import Prepared

    context = notice_context(
        number=number,
        event=event,
        url=sign_in_url(request_path(number, request_id, portal=portal)),
        laboratory=lab_name(),
    )
    subject, body = render_notice(context)
    return Prepared(to=user.email, subject=subject, body=body, event=event)


# Recording -----------------------------------------------------------------------------------


class _Batch:
    """Notices of one change to one request, recorded in the outbox, one per recipient. Ids and
    codes only. Their first attempt comes once the change commits, sharing one wait for the mail
    server with every other notice the transaction recorded (jobs.outbox.send_after_commit), so a
    bulk action waits for a slow mail server about once."""

    def __init__(self, request):
        from jobs import outbox

        self.number = request.number
        self.request_id = request.pk
        # Registered where the batch began: gone once the transaction commits, or once the
        # savepoint the batch began in rolls back (taking the batch's notices with it).
        self.dispatch = outbox.dispatch()
        self.notices = {}  # user pk -> id of the jobs.models.Notice recorded in this change

    def add(self, user, event, entry=None):
        from jobs import outbox
        from jobs.models import Notice

        pk = self.notices.get(user.pk)
        # The row as this transaction holds it now: a savepoint that rolled back since took
        # back what it recorded or added, and a notice it took is recorded again.
        notice = Notice.objects.filter(pk=pk).first() if pk is not None else None
        if notice is None:
            notice = outbox.record(
                recipient=user,
                topic=TOPIC,
                object_id=self.request_id,
                reference=self.number,
                events=[event],
                # How the notice was addressed: a portal account is told only client events.
                data={"portal": user.client_id is not None, "entries": {}},
            )
            self.notices[user.pk] = notice.pk
            outbox.send_after_commit([notice.pk])
        elif event not in notice.events:
            notice.events = sorted({*notice.events, event})
        if event in FOLLOW_EVENTS:
            notice.data["follow_version"] = user.follow_version
        if event == "mentioned":
            notice.data["mention_entry"] = entry.pk
        elif entry is not None:  # a notice about a reply rests on that reply
            ids = notice.data.setdefault("entries", {}).setdefault(event, [])
            if entry.pk not in ids:
                ids.append(entry.pk)
        notice.save(update_fields=["events", "data"])
        return notice.pk


def _notify(request, user, event, entry=None):
    connection = transaction.get_connection()
    if not connection.in_atomic_block:  # services always run atomically; be safe regardless
        with transaction.atomic():
            return _batch(request).add(user, event, entry)
    return _batch(request).add(user, event, entry)


def _batch(request):
    """This change's batch for `request`. A batch lasts while the dispatch it began with is still
    due to run at commit: once the transaction commits, or the savepoint the batch began in rolls
    back, the next change on the same instance starts a new batch."""
    from jobs import outbox

    batch = getattr(request, "_pending_notices", None)
    if batch is None or not outbox.is_pending(batch.dispatch):
        batch = _Batch(request)
        request._pending_notices = batch
    return batch


# Checked and worded at each sending attempt (jobs.outbox) --------------------------------------


def hold_staff_recipient(user_id):
    """Hold the region policy, team laboratories and grants through delivery. Access changes
    take the gates before ticket and account locks, so never wait for a gate here."""
    from accounts.acting import try_hold_access
    from jobs.outbox import BusyRecipient

    if not try_hold_access([user_id]):
        raise BusyRecipient


def hold_ticket_notice(notice, scope):
    """Hold, until the attempt's transaction ends, the rows the decision about `notice` rests on,
    and read the request and the recipient after them. A change to any of these rows waits until
    the notice has been sent, so it goes out only on the reading it was decided from:

    - always: the request (reassignment, a status change, a reply withdrawn lock it), the
      recipient's account (deactivation, an organization move) and the request's category
      (restriction);
    - scope "portal": the recipient's portal access grants;
    - scope "staff": the recipient's roles, read and held in one statement (the decision takes
      them from that reading, so a role granted after it does not count), the request's team,
      held only against adding a member or changing a lead (key share), so assigning other
      tickets goes on, and the recipient's membership of it;
    - scope "breach": as "staff", and all of the team's memberships.

    The request is waited for briefly (the outbox's lock_timeout); the rest are taken without
    waiting, so the attempt never waits while holding a lock a writer needs, and a busy row leaves
    the notice for a later attempt. Returns (request, user, roles), roles None for "portal", or
    (None, None, None)."""
    from accounts.models import User
    from accounts.roles import held_roles
    from clients.models import PortalAccess
    from jobs.locks import share_lock
    from taxonomy.models import RequestCategory
    from teams.models import Team, TeamMembership

    from .models import ServiceRequest

    if scope != "portal":
        hold_staff_recipient(notice.recipient_id)
    if not share_lock(ServiceRequest, [notice.object_id]):
        return None, None, None
    share_lock(User, [notice.recipient_id], nowait=True)
    request = ServiceRequest.objects.filter(pk=notice.object_id).first()
    user = User.objects.filter(pk=notice.recipient_id).first()
    if request is None or user is None:
        return None, None, None
    share_lock(RequestCategory, [request.category_id], nowait=True)
    if scope == "portal":
        grants = PortalAccess.objects.filter(user=user).values_list("pk", flat=True)
        share_lock(PortalAccess, grants, nowait=True)
        return request, user, None
    roles = held_roles(user, nowait=True, mode="key share")
    # The team first: a member is added under its lock (teams.services), so the memberships read
    # next cannot gain one before the notice is sent.
    share_lock(Team, [request.team_id], nowait=True, mode="key share")
    memberships = TeamMembership.objects.filter(team_id=request.team_id)
    if scope != "breach":
        memberships = memberships.filter(user=user)
    share_lock(
        TeamMembership, memberships.values_list("pk", flat=True), nowait=True, mode="key share"
    )
    return request, user, roles


def _replies_still_visible(entries):
    """Events about a reply whose reply is still client-visible now (not withdrawn since)."""
    from .models import RequestEntry
    from .visibility import client_visible

    return {
        event
        for event, ids in (entries or {}).items()
        if client_visible(RequestEntry.objects.filter(pk__in=ids)).exists()
    }


def _client_events_still_true(request, events):
    """A status event applies only while the request still has that status: a client who
    replied since (reopening it) is not told it waits for them or is resolved."""
    from .models import Status

    holds = {"waiting_client": Status.WAITING_CLIENT, "resolved": Status.RESOLVED}
    if any(event.startswith("approval_") for event in events):
        from approvals.selectors import client_state

        current = "approval_" + client_state(request)
        events = {e for e in events if not e.startswith("approval_") or e == current}
    return {e for e in events if e not in holds or request.status == holds[e]}


def portal_event(request, user, events):
    """The highest-priority current event, including a status coalesced with a reply."""
    events = _client_events_still_true(request, events & CLIENT_EVENTS)
    if not events or user.pk not in {u.pk for u in client_recipients(request)}:
        return None
    return next(e for e in CLIENT_PRECEDENCE if e in events)


def _staff_event(notice, request, user, events):
    """One message, even for a follower with another independent reason to receive mail."""
    from .follow_models import NoteMention, TicketFollow
    from .models import AuthorCapacity, EntryKind

    if "mentioned" in events and (
        NoteMention.objects.filter(
            entry_id=notice.data.get("mention_entry"),
            entry__request=request,
            entry__kind=EntryKind.NOTE,
            entry__author_capacity=AuthorCapacity.LABORATORY,
            user=user,
        )
        .exclude(entry__author=user)
        .exists()
    ):
        return "mentioned"
    if user.pk == request.assignee_id:
        if "assigned" in events:
            return "assigned"
        if "client_reply" in events:
            return "client_reply"
    if "follow_reply" in events and not notice.data.get("entries", {}).get("follow_reply"):
        events.discard("follow_reply")
    follow_event = next((event for event in FOLLOW_EVENTS if event in events), None)
    if (
        follow_event
        and TicketFollow.objects.filter(
            ticket=request, user=user, following=True, version=notice.data.get("follow_version")
        ).exists()
    ):
        return follow_event
    return None


def prepare_request_notice(notice):
    """`notice` (topic desk.request) worded for sending, or None when it no longer applies."""
    portal = bool(notice.data.get("portal"))
    request, user, roles = hold_ticket_notice(notice, "portal" if portal else "staff")
    if request is None:
        return None
    entries = notice.data.get("entries") or {}
    stale = set(entries) - _replies_still_visible(entries)
    events = set(notice.events) - stale  # e.g. a reply withdrawn before the notice went out
    if "duplicate_closed" in events and _duplicate_recipient(
        request, user, portal=portal, roles=roles
    ):
        event = "duplicate_closed"
    elif portal:
        from ticket_mail import outbound

        event = portal_event(request, user, events)
        if not event or outbound.covers(user.email, entries.get("reply")):
            return None
    else:
        if not staff_recipient(user, request, roles):
            return None
        event = _staff_event(notice, request, user, events)
        if not event:
            return None
    if not user.email:
        return None
    return prepared(
        user=user, number=request.number, request_id=request.pk, event=event, portal=portal
    )


# Service target breaches ---------------------------------------------------------------------


def breach_roles(request):
    """[(user id, role)] responsible for `request` now: the assignee and the team's leads, or
    every member of the team when it has neither. Accounts only; checked by the callers."""
    from teams.models import TeamMembership

    memberships = TeamMembership.objects.filter(team_id=request.team_id)
    lead_ids = set(memberships.filter(is_lead=True).values_list("user_id", flat=True))
    chosen = []
    if request.assignee_id is not None:
        chosen.append((request.assignee_id, "assignee"))
    chosen += [(pk, "lead") for pk in sorted(lead_ids - {request.assignee_id})]
    if not chosen:
        chosen = [(pk, "member") for pk in sorted(memberships.values_list("user_id", flat=True))]
    return chosen


def breach_recipients(request):
    """[(staff account, role)] to tell that `request` passed a service target: the assignee and
    the leads of the request's team; when it has neither, every member of the team. Only active
    staff who can read the request and have not turned their notices off (never the scheduled
    jobs' account)."""
    from accounts.models import User

    chosen = breach_roles(request)
    users = User.objects.in_bulk([pk for pk, _role in chosen])
    return [
        (users[pk], role)
        for pk, role in chosen
        if pk in users and staff_recipient(users[pk], request)
    ]


def breach_still_running(clock, which, now):
    """Whether `clock`'s `which` clock ("first_response" or "resolution") is past due and not met
    at `now` (a resolution clock paused while waiting is not running). Past due means after the
    due time, as service_levels.rules counts it: at the due time itself it is still on time."""
    if clock is None:
        return False
    due = getattr(clock, f"{which}_due_at")
    met = getattr(clock, f"{which}_met_at")
    paused = which == "resolution" and clock.paused_since is not None
    return due is not None and met is None and not paused and due < now


def _same_run(clock, which, run):
    """Whether the clock's breach run is still the one this notice was recorded in: resolving,
    or a recalculated due time, ends the run the notice belongs to, and a later breach starts a
    new one (service_levels.jobs), even at the same instant."""
    current = getattr(clock, f"{which}_breach_run")
    return current is not None and run is not None and str(current) == str(run)


def prepare_breach_notice(notice):
    """`notice` (topic desk.breach) worded for sending, or None when it no longer applies: the
    request was resolved or its clock met, paused or recalculated since (another run of the
    clock), or the person is no longer among those responsible now (the assignee and the leads, or
    the members while the ticket has neither), cannot read the request, or turned notices off."""
    from service_levels.models import RequestClock

    from .models import Status

    which, role = notice.data.get("clock"), notice.data.get("role")
    if which not in BREACH_EVENTS or role not in BREACH_ROLES:
        return None
    request, user, roles = hold_ticket_notice(notice, "breach")
    if request is None or request.status in (Status.RESOLVED, Status.CLOSED):
        return None
    clock = RequestClock.objects.filter(request=request).first()
    if not (
        breach_still_running(clock, which, timezone.now())
        and _same_run(clock, which, notice.data.get("run"))
    ):
        return None
    if not (
        user.email
        and user.pk in {pk for pk, _role in breach_roles(request)}
        and staff_recipient(user, request, roles)
    ):
        return None
    return prepared(
        user=user,
        number=request.number,
        request_id=request.pk,
        event=BREACH_EVENTS[which],
        portal=False,
    )
