"""Emergency access: patient information on one ticket, or one restricted ticket, without the usual
grant (docs/product.md "Emergency access").

Who. Staff the laboratory names as eligible hold the capability "Can use emergency access"
(accounts.roles.EMERGENCY_CAPABILITY), given to a person or a role group in the admin console like
the others; nobody holds it until the laboratory names someone, so the feature is off until then.
A client portal account holds no capability, so it never has emergency access. Staff who can
view patient information (view_patient_information) need none and cannot start one.

What. A use (desk.models.EmergencyAccess) names one ticket the person may read and gives, from
when it starts until MINUTES later by the database's clock, what view_patient_information gives on
that ticket only: its patient-marked answers and its person-level keys, each revealed one at a
time with its own record (request_forms.services.reveal_value, links.services.reveal_person_key;
their change events carry the use's id as `emergency`). It gives nothing else: no other ticket, no
search by a patient key, no link page, no change to patient fields or person-level links.

Every check (`patient_grant`) reads the use in the statement that compares its end with the
database's clock at the start of the transaction (accounts.grant_ends.TransactionTime), and the
capability as the account holds it then: a use gives something only while the account may use
emergency access, so removing the capability, the account's staff role or the account itself
stops it at once (given back before the use's end, the use gives again until its end), and a
reveal under way holds them (accounts.acting.hold_actor) until it commits, as for every grant. A
page drawn while a use was in force offers Reveal; a reveal sent after the end is refused as one
by anyone without the grant.

Starting. `start` holds the acting account, takes the account's own lock (START_LOCK) so two
starts of one person take turns, and decides from the account and the ticket as they stand then:
an active staff account with a laboratory role and the capability, without view_patient_information,
on a ticket it may open (desk.selectors.openable_requests: one it may read, or a restricted ticket
it opened with emergency access) that holds patient information hidden from it
(`has_hidden_patient_information`), with no use of its own in force on it. It records the use with
the reason (a code) and the person's explanation, a change event
(`emergency_access.started`, with the ticket, the kind, the reason code, the start and the end,
never the explanation), and a notice to each supervisor and each holder of "Can review access
and audit records", the person excepted (TOPIC), in one transaction.

Told. The notice is worded from desk.notifications' allow-list (the ticket number, a fixed phrase,
the laboratory's name and a sign-in link): to a reviewer, the use's page under Access review; to a
supervisor who is not one, the ticket's Who opened it page. Checked again at sending
(`prepare_emergency_notice`): the recipient still an active staff account with an address and
still a supervisor or a reviewer. Sent whatever the person chose for their own email notices, and
only where the deployment sends email (jobs.outbox): it is how the laboratory learns at once that
the usual grant was set aside.

Reviewed. Each use waits on Access review's Emergency access tab until someone other than the
person records a review, once it has ended (audit_review.emergency; the database refuses any
other review, desk migration 0008).

Opening a restricted ticket. A ticket in a restricted category is read by its team's members and
supervisors (desk.selectors.staff_requests). A use of kind RESTRICTED_TICKET lets an eligible person
who cannot read it open that one ticket, from its start until MINUTES later, as its team's members
read it, and change nothing: the ticket's page (its conversation, details, form details and links),
its files and, with the patient-information grant (the capability, or a use of the other kind
started on it meanwhile), the reveals of its patient information. These reads go through
desk.selectors.openable_requests; every list, search, count, timeline, notice and change goes
through staff_requests, so the ticket is in none of them and no change to it is accepted. The use
gives this only while the account may use emergency access and cannot read the ticket otherwise
(`opening`, `opened_ticket_ids`), read in the statement that decides, as for the other kind. Each
access record of a read that way names the use (core.models.AccessRecord.emergency_use_id), which
its review page lists. Starting one decides from the account and the ticket as they stand: an
eligible account (view_patient_information does not matter here), a ticket within the account's
location and team limits that it cannot read, with no use of this kind of its own in
force on it. The page that starts one shows the
ticket's number and its team only, and only to an eligible account; to anyone else a ticket it
cannot read answers 404, as everywhere.
"""

from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.models import DateTimeField, ExpressionWrapper, Q, Value

from accounts.acting import acting_change
from accounts.grant_ends import TransactionTime
from accounts.roles import EMERGENCY_CAPABILITY, REVIEW_CAPABILITY, ROLES, has_capability, has_role

from .models import EmergencyAccess, EmergencyKind, EmergencyReason, ServiceRequest

MINUTES = 60
DURATION = timedelta(minutes=MINUTES)
EXPLANATION_LIMIT = 1000
# Advisory lock of one person's starts (PostgreSQL's two-key form): the second key is the account.
START_LOCK = 19570
INT4 = 2**31 - 1
TOPIC = "desk.emergency"  # jobs.registry.NOTICE_TOPICS
EVENT = "emergency_access"  # desk.notifications.PHRASES
TICKET_EVENT = "emergency_ticket"  # the same, for opening a restricted ticket
EVENTS = {
    EmergencyKind.PATIENT_INFORMATION: EVENT,
    EmergencyKind.RESTRICTED_TICKET: TICKET_EVENT,
}
SUPERVISOR_GROUPS = ("supervisor", "admin")  # desk.permissions: admin includes the supervisor role

# The grant a check found: the capability itself, rather than a use.
BY_CAPABILITY = "capability"

NOT_ELIGIBLE = "Your account cannot use emergency access."
ALREADY_HOLDS = (
    "You can see patient information without emergency access, so none was started. Open the "
    "ticket and reveal it there."
)
EXPLANATION_REQUIRED = "Say why you need it, without patient information."
NOTHING_HIDDEN = (
    "This ticket holds no patient information hidden from you, so emergency access was not started."
)
REASON_REQUIRED = "Choose why you need it."
OPEN_NOT_NEEDED = (
    "You can open this ticket without emergency access, so none was started. Open it from Find."
)


def is_eligible(user):
    """An active staff account with a laboratory role that holds the capability, as it stands in
    this transaction."""
    return (
        user.is_authenticated
        and user.is_active
        and user.client_id is None
        and has_role(user, *ROLES)
        and has_capability(user, EMERGENCY_CAPABILITY)
    )


def _in_force_now():
    """A use in force by the database's clock at the start of this transaction: started by then
    (a use another transaction recorded later is not one yet) and not ended."""
    now = TransactionTime()
    return Q(started_at__lte=now, ends_at__gt=now)


def in_force(user, ticket_id, kind=EmergencyKind.PATIENT_INFORMATION, *, begun=True):
    """The person's use of `kind` on the ticket in force by the database's clock at the start of
    this transaction (the latest, should there be two), or None. With `begun=False`, also a use
    another transaction started since that moment: `start` takes such a use as one in force, so a
    start that waited for another start of the same person starts nothing. Says nothing about
    whether the account may still use it (`patient_grant`)."""
    if not user.is_authenticated or ticket_id is None:
        return None
    when = _in_force_now() if begun else Q(ends_at__gt=TransactionTime())
    return (
        EmergencyAccess.objects.filter(when, user_id=user.pk, ticket_id=ticket_id, kind=kind)
        .order_by("-ends_at", "-pk")
        .first()
    )


def patient_grant(user, ticket_id):
    """What lets this account see the patient information on ticket `ticket_id`: BY_CAPABILITY
    (view_patient_information, which opens every ticket the account may read), the use in force
    on the ticket while the account may use emergency access, or None. The caller has decided that
    the account may read the ticket."""
    from request_forms.selectors import may_see_patient_information

    if may_see_patient_information(user):
        return BY_CAPABILITY
    if not is_eligible(user):
        return None
    return in_force(user, ticket_id)


def sees_patient_information(user, ticket_id):
    return patient_grant(user, ticket_id) is not None


def opened_ticket_ids(user):
    """The ids of the tickets this account opened with emergency access whose use is in force by
    the database's clock at the start of this transaction, as a subquery
    (desk.selectors.openable_requests), or None for an account that is not a staff account. Whether
    the account may use emergency access (`is_eligible`: active, a laboratory role, the capability
    given directly and not ended, or through a group) is decided inside the subquery, in the
    statement that runs it, not when the query is built: removing the capability, the role or the
    account itself stops every such use at the next statement, and giving it back before the use's
    end gives again, also for a query built before."""
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from django.db.models import Exists, OuterRef

    from accounts.roles import direct_grants

    if getattr(user, "pk", None) is None or not user.is_authenticated:
        return None
    if user.client_id is not None:
        return None
    account = get_user_model()
    grant = {
        "permission__codename": EMERGENCY_CAPABILITY,
        "permission__content_type__app_label": "accounts",
    }
    active_staff = Exists(
        account.objects.filter(pk=OuterRef("user_id"), is_active=True, client_id__isnull=True)
    )
    role = Exists(
        account.groups.through.objects.filter(user_id=OuterRef("user_id"), group__name__in=ROLES)
    )
    direct = Exists(direct_grants(user_id=OuterRef("user_id"), **grant))
    through_group = Exists(
        Group.permissions.through.objects.filter(group__user=OuterRef("user_id"), **grant)
    )
    return (
        EmergencyAccess.objects.filter(
            _in_force_now(), user_id=user.pk, kind=EmergencyKind.RESTRICTED_TICKET
        )
        .filter(active_staff, role)
        .filter(direct | through_group)
        .values("ticket_id")
    )


# The grant `open_grant` found: the account reads the ticket the usual way, rather than by a use.
BY_READING = "reading"


def open_grant(user, ticket_id):
    """How this staff account may open ticket `ticket_id` on its own pages, decided once:
    BY_READING (desk.selectors.staff_requests holds it), else its use of kind RESTRICTED_TICKET in
    force there while the account may use emergency access, else None. A caller that decides
    access and records the read (core.access.note's `emergency_use`) takes both from this one
    decision, so the record names the use exactly when the use is what let the account in."""
    from .selectors import emergency_requests, staff_requests

    if ticket_id is None:
        return None
    if staff_requests(user).filter(pk=ticket_id).exists():
        return BY_READING
    if not emergency_requests(user).filter(pk=ticket_id).exists():
        return None
    return in_force(user, ticket_id, kind=EmergencyKind.RESTRICTED_TICKET)


def opening_of(grant):
    """The use in an `open_grant` result, or None."""
    return grant if isinstance(grant, EmergencyAccess) else None


def opening(user, ticket_id):
    """The use of emergency access by which this account opens ticket `ticket_id`: its use of kind
    RESTRICTED_TICKET in force there, while the account may use emergency access and cannot read
    the ticket otherwise (desk.selectors.staff_requests); None when it reads the ticket the usual
    way or not at all. What the page drawn for it offers (nothing to change) and the access
    records of what it reads (naming the use) follow from this. Read in the same reading as the
    access decision (core.concurrency.one_reading), or use `open_grant` for both."""
    if ticket_id is None or not is_eligible(user):
        return None
    return opening_of(open_grant(user, ticket_id))


def opening_id(user, ticket_id):
    """`opening`'s use, by id (core.access.note's `emergency_use`), or None."""
    use = opening(user, ticket_id)
    return use.pk if use is not None else None


def may_offer_opening(user, ticket_id):
    """Whether to offer this account to open ticket `ticket_id` with emergency access: it may use
    emergency access, the ticket exists and the account cannot open it otherwise, a use of its own
    in force included. Says nothing to an account that may not use emergency access, so a ticket it
    cannot read stays indistinguishable from a missing one."""
    from .selectors import emergency_requests, openable_requests

    if ticket_id is None or not emergency_requests(user).filter(pk=ticket_id).exists():
        return False
    return not openable_requests(user).filter(pk=ticket_id).exists()


def emergency_marker(grant):
    """What a reveal's change event adds for `grant`: the use's id, when a use gave it."""
    return {"emergency": grant.pk} if isinstance(grant, EmergencyAccess) else {}


def has_hidden_patient_information(ticket):
    """Whether the ticket holds patient information a person without the grant sees only as a
    placeholder: a current person-level link, or a current patient-marked answer with a value
    (a cleared one shows nothing). The links and the answers are read in one statement, so a
    change saved meanwhile (a link added, then an answer cleared) is seen whole or not at all."""
    from django.contrib.postgres.expressions import ArraySubquery
    from django.db.models import Exists, F, OuterRef
    from django.db.models.functions import JSONObject

    from links.models import LinkAttachment
    from request_forms import kinds
    from request_forms.models import FieldValue

    links = LinkAttachment.objects.filter(
        request=OuterRef("pk"), is_person=True, removed_at__isnull=True
    )
    answers = (
        FieldValue.objects.filter(filled_form__request=OuterRef("pk"), superseded_at__isnull=True)
        .filter(Q(holds_patient_information=True) | Q(field__holds_patient_information=True))
        .values(answer=JSONObject(kind=F("kind"), value=F("value")))
    )
    reading = (
        ServiceRequest.objects.filter(pk=ticket.pk)
        .annotate(person_link=Exists(links), answers=ArraySubquery(answers))
        .values("person_link", "answers")
        .first()
    )
    if reading is None:
        return False
    if reading["person_link"]:
        return True
    # Only an answer the ticket shows (request_forms.selectors.staff_values): a cleared one is none.
    return any(kinds.display(answer["kind"], answer["value"]) for answer in reading["answers"])


def ticket_state(user, ticket):
    """What the ticket's page says about emergency access to this reader: `opened`, the use by
    which the reader opened this restricted ticket (`opening`; the page then offers nothing to
    change); `use`, the reader's use in force on its patient information (only while it gives
    something); and `offer`, whether to offer to start one of those (the reader may use emergency
    access, lacks the usual grant, has none in force here, and the ticket holds patient information
    hidden from them)."""
    if getattr(ticket, "work_only", False):
        return {"opened": None, "use": None, "offer": False}
    opened = opening(user, ticket.pk)
    grant = patient_grant(user, ticket.pk)
    if isinstance(grant, EmergencyAccess):
        return {"opened": opened, "use": grant, "offer": False}
    offer = grant is None and is_eligible(user) and has_hidden_patient_information(ticket)
    return {"opened": opened, "use": None, "offer": offer}


# Starting ----------------------------------------------------------------------------------


def _lock_starts(user_id):
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [START_LOCK, user_id % INT4])


def hold_ticket(scope, ticket_id):
    """Hold the ticket's placement and category for an emergency access decision, then
    check scope again in a fresh statement after any lock wait."""
    from jobs.locks import share_lock
    from taxonomy.models import RequestCategory

    ticket_id = scope.values_list("pk", flat=True).get(pk=ticket_id)
    share_lock(ServiceRequest, [ticket_id])
    category_id = scope.values_list("category_id", flat=True).get(pk=ticket_id)
    share_lock(RequestCategory, [category_id])
    return scope.get(pk=ticket_id)


def clean_reason(reason):
    if reason not in EmergencyReason.values:
        raise ValidationError({"reason": REASON_REQUIRED})
    return reason


def clean_explanation(explanation):
    explanation = (explanation or "").strip()
    if not explanation:
        raise ValidationError({"explanation": EXPLANATION_REQUIRED})
    if len(explanation) > EXPLANATION_LIMIT:
        raise ValidationError(
            {"explanation": f"Keep it to {EXPLANATION_LIMIT} characters or fewer."}
        )
    return explanation


class AlreadyInForce(Exception):
    """The person already has a use in force on the ticket: `use`."""

    def __init__(self, use):
        super().__init__("Emergency access is already in force on this ticket.")
        self.use = use


@acting_change
def start(*, actor, ticket_id, reason, explanation, kind=EmergencyKind.PATIENT_INFORMATION):
    """Start a use of emergency access of `kind` on ticket `ticket_id` for `actor`, for MINUTES
    from now by the database's clock: to the patient information on a ticket it may open, or to
    open a restricted ticket it cannot read (RESTRICTED_TICKET). Raises PermissionDenied when the
    account may not use emergency access, ValidationError when it needs none or the reason or
    explanation is refused, AlreadyInForce, and ServiceRequest.DoesNotExist when the ticket is not
    one it may open (for the patient information) or does not exist (to open it). Returns the
    use."""
    from audit_review.reviews import roles_label
    from core.audit import record_event
    from core.request_logging import current_request_id
    from request_forms.selectors import may_see_patient_information

    from .selectors import emergency_requests, openable_requests, staff_requests
    from .services import current_staff

    if kind not in EmergencyKind.values:
        raise ValueError(f"Unknown kind of emergency access {kind!r}.")
    if getattr(actor, "pk", None) is None or not actor.is_authenticated:
        raise PermissionDenied(NOT_ELIGIBLE)
    reason = clean_reason(reason)
    explanation = clean_explanation(explanation)
    _lock_starts(actor.pk)  # after the hold (acting_change), so two starts of one person take turns
    try:
        actor = current_staff(actor)  # the account as held, not the request's copy
    except PermissionDenied:
        raise PermissionDenied(NOT_ELIGIBLE) from None
    if not has_capability(actor, EMERGENCY_CAPABILITY):
        raise PermissionDenied(NOT_ELIGIBLE)
    if kind == EmergencyKind.RESTRICTED_TICKET:
        ticket = hold_ticket(emergency_requests(actor), ticket_id)
        if staff_requests(actor).filter(pk=ticket.pk).exists():
            raise ValidationError(OPEN_NOT_NEEDED)
        existing = in_force(actor, ticket.pk, kind=kind, begun=False)
        if existing is not None:
            raise AlreadyInForce(existing)
    else:
        ticket = hold_ticket(openable_requests(actor, assignments=False), ticket_id)
        if may_see_patient_information(actor):
            raise ValidationError(ALREADY_HOLDS)
        existing = in_force(actor, ticket.pk, begun=False)
        if existing is not None:
            raise AlreadyInForce(existing)
        if not has_hidden_patient_information(ticket):
            raise ValidationError(NOTHING_HIDDEN)
    now = TransactionTime()
    use = EmergencyAccess.objects.create(
        user=actor,
        user_name=actor.get_full_name() or actor.get_username(),
        user_username=actor.get_username(),
        user_roles=roles_label(actor),
        ticket=ticket,
        kind=kind,
        reason=reason,
        explanation=explanation,
        started_at=now,
        ends_at=ExpressionWrapper(now + Value(DURATION), output_field=DateTimeField()),
        request_ref=current_request_id(),
    )
    use.refresh_from_db(fields=["started_at", "ends_at"])
    record_event(
        actor=actor,
        action="emergency_access.started",
        obj=use,
        after={
            "ticket": ticket.pk,
            "kind": use.kind,
            "reason": use.reason,
            "started_at": use.started_at.isoformat(),
            "ends_at": use.ends_at.isoformat(),
        },
    )
    _record_notices(use)
    return use


# Notices -----------------------------------------------------------------------------------


def _holders(codename):
    """Ids of the active staff accounts with a laboratory role that hold `codename`, directly
    (while the grant has not ended) or through a group."""
    from django.contrib.auth import get_user_model

    from accounts.roles import direct_grants

    grant = {"codename": codename, "content_type__app_label": "accounts"}
    direct = direct_grants(**{f"permission__{key}": value for key, value in grant.items()})
    return set(
        get_user_model()
        .objects.filter(is_active=True, client_id__isnull=True, groups__name__in=ROLES)
        .filter(
            Q(pk__in=direct.values("user_id"))
            | Q(**{f"groups__permissions__{key}": value for key, value in grant.items()})
        )
        .values_list("pk", flat=True)
    )


def told(use):
    """The accounts told of `use` when it starts: every active supervisor (the supervisor or admin
    role) and every reviewer (a laboratory role and "Can review access and audit records") with an
    email address, except the person who used it and automated accounts."""
    from django.contrib.auth import get_user_model

    from accounts.directory import human_accounts
    from region_access.scope import ticket_recipients
    from teams import access as team_access
    from teams.models import TeamMembership

    from .selectors import ticket_limits_off

    supervisors = set(
        get_user_model()
        .objects.filter(is_active=True, client_id__isnull=True, groups__name__in=SUPERVISOR_GROUPS)
        .values_list("pk", flat=True)
    )
    ids = (supervisors | _holders(REVIEW_CAPABILITY)) - {use.user_id}
    candidates = human_accounts(
        get_user_model().objects.filter(
            ticket_recipients(use.ticket),
            team_access.team_recipients(use.ticket),
            pk__in=ids,
            is_active=True,
        )
    )
    if use.ticket.category.is_restricted:
        members = TeamMembership.objects.filter(team_id=use.ticket.team_id)
        candidates = candidates.filter(
            ticket_limits_off() | Q(pk__in=supervisors) | Q(pk__in=members.values("user_id"))
        )
    return list(candidates.exclude(email="").order_by("pk"))


def _record_notices(use):
    from jobs import outbox

    notices = [
        outbox.record(
            recipient=account,
            topic=TOPIC,
            object_id=use.pk,
            reference=use.ticket.number,
            events=[EVENTS[use.kind]],
            data={"use": use.pk},
        )
        for account in told(use)
    ]
    outbox.send_after_commit([notice.pk for notice in notices])


def _review_path(use_id):
    from django.urls import reverse

    return reverse("access_review:emergency-use", args=[use_id])


def _hold_recipient(recipient_id):
    """Hold, until the attempt's transaction ends (jobs.outbox), the rows the decision about a
    notice's recipient rests on, and decide from them alone: its account row (an address change,
    a deactivation), read after it is held; its group memberships, read and held in one statement
    (jobs.locks.hold_group_names), which give its roles; and its grants of "Can review access and
    audit records", its own (in force) and those of the groups held, of which only the rows found
    when held count, so a grant given after this reading does not choose the review page. Taken
    without waiting, so a row someone is changing leaves the notice for a later attempt. Returns
    (account, roles, reviewer), or (None, set(), False)."""
    from django.contrib.auth.models import Group

    from accounts.models import User
    from accounts.roles import direct_grants, expand_roles
    from jobs.actor import is_system_account
    from jobs.locks import hold_group_names, share_lock

    share_lock(User, [recipient_id], nowait=True)
    account = (
        User.objects.filter(pk=recipient_id, is_active=True, client_id__isnull=True)
        .exclude(email="")
        .first()
    )
    if account is None or is_system_account(account):
        return None, set(), False
    names = hold_group_names(account.pk, nowait=True, mode="key share")
    grant = {
        "permission__codename": REVIEW_CAPABILITY,
        "permission__content_type__app_label": "accounts",
    }
    direct = direct_grants(user_id=account.pk, **grant).values_list("pk", flat=True)
    held_direct = share_lock(User.user_permissions.through, direct, nowait=True)
    through_groups = Group.permissions.through.objects.filter(group__name__in=names, **grant)
    held_groups = share_lock(
        Group.permissions.through, through_groups.values_list("pk", flat=True), nowait=True
    )
    return account, expand_roles(names), bool(held_direct or held_groups)


def prepare_emergency_notice(notice):
    """At each sending attempt (jobs.outbox): None when the notice no longer applies (the use is
    gone, or the recipient is no longer an active staff account with an address that is a
    supervisor or a reviewer); otherwise the notice, worded from desk.notifications' allow-list,
    with a link to the use's review page for a reviewer and to the ticket's Who opened it page for
    a supervisor who is not one. The rows the decision rests on are held until the notice is sent
    (`_hold_recipient`); one someone is changing leaves it for a later attempt."""
    from django.urls import reverse

    from accounts.roles import ROLES
    from jobs.locks import share_lock
    from jobs.outbox import Prepared
    from taxonomy.models import RequestCategory

    from . import notifications
    from .permissions import SUPERVISOR_ROLES
    from .selectors import review_requests

    use = EmergencyAccess.objects.filter(pk=notice.object_id).first()
    if use is None or notice.recipient_id == use.user_id:
        return None
    notifications.hold_staff_recipient(notice.recipient_id)
    share_lock(ServiceRequest, [use.ticket_id], nowait=True)
    share_lock(RequestCategory, [use.ticket.category_id], nowait=True)
    recipient, roles, reviewer = _hold_recipient(notice.recipient_id)
    if recipient is None or not roles.intersection(ROLES):
        return None
    if not review_requests(recipient, roles=roles).filter(pk=use.ticket_id).exists():
        return None
    if reviewer:
        path = _review_path(use.pk)
    elif roles.intersection(SUPERVISOR_ROLES):
        path = reverse("desk:request-access", args=[use.ticket_id])
    else:
        return None
    event = EVENTS[use.kind]
    context = notifications.notice_context(
        number=use.ticket.number,
        event=event,
        url=notifications.sign_in_url(path),
        laboratory=notifications.lab_name(),
    )
    subject, body = notifications.render_notice(context)
    return Prepared(to=recipient.email, subject=subject, body=body, event=event)
