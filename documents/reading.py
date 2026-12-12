"""Reading of controlled documents: who is asked to read each version, and their acknowledgements
(docs/product.md "Controlled documents", Reading).

Assigning. A supervisor assigns a document for reading to people, to teams and to laboratory
roles, and removes an assignment with a reason. A team's members are those it has at each moment,
and a role's holders the accounts given that role at each moment: a person who joins the team, or is
given the role, later is asked too. Only the role itself counts: the Administrator role, which also
does the operational roles' work elsewhere, does not make its holders holders of those roles here.
For a document naming a performing laboratory, only members of its teams are assigned. A team
itself must still belong to that laboratory. Joining a team there or moving a team there can
therefore add readers by name or role too.
Nothing is asked for a document that is retired or being retired, and reading is never a condition
for other work.

Who is asked, and from when. A reading request asks one person to read one version, from a
laboratory day (`asked_on`). Requests are written at the moments that decide them, so nothing has
to run on the day a version takes effect:
- when a version is given its effective date, everyone assigned then is asked from that day;
- when a document is assigned, someone joins an assigned team or someone is given an assigned role,
  each person that adds is asked to read the version in effect, from that day, and the version due
  to take effect, from its day.
A version marked as needing no new reading asks only those who have not acknowledged the version
it replaces, or, when that one needed no new reading either, the one before it, back to the last
version that needed reading. A request already written is not written again. These writers hold
one lock (hold_audience) once they have written their own rows (a role given: before it writes
the role membership) and before they read who is assigned and which versions are in effect, so an
assignment, a member added to a team, a role given and an effective date set at the same moment
each see the others.

Acknowledging. The person opens the version in effect and acknowledges it with a sign-off (meaning
Acknowledged) of the document and the version as shown, its file's
checksum included. A request not acknowledged lapses, and stays on record, when its version is no
longer in effect: the next version took effect or the document was retired.

Who is asked now. A request is on its person's To read list while its version is in effect, from
its day, until it is acknowledged, and while the document is still assigned to the person, to a
team they belong to or to a role they hold. A person removed from a team, a role taken away, or a
removed assignment, leaves the requests written as they were; the pages then show them as no longer
assigned.
"""

from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Exists, F, OuterRef, Q
from django.http import Http404

from accounts.acting import hold_actor
from accounts.roles import ROLE_LABELS, ROLES, has_role
from core import history, signoffs
from core.audit import record_event
from core.models import SignOffMeaning
from core.modules import lock_enabled
from core.signing import signing_attempt
from jobs.locks import share_lock
from teams.models import Team, TeamMembership

from . import services
from .models import Document, ReadingAssignment, ReadingRequest, Version, VersionState

SIGNED_RECORD = "documents.reading"
# pg_advisory_xact_lock key of who is asked: "LabOpRdg" in ASCII (nonconformance.recurrence holds
# "LabOpRec").
AUDIENCE_LOCK = 5503788312949843047

ASSIGN_RETIRED = "This document is retired or being retired: it is not assigned for reading."
ASSIGN_ONE = "Choose one of a team, a role or a person."
ASSIGN_NONE = "Choose a team, a role or a person."
ASSIGNED_TEAM = "This team is already assigned."
ASSIGNED_ROLE = "This role is already assigned."
ASSIGNED_PERSON = "This person is already assigned."
CHOOSE_ROLE = "Choose a laboratory role."
ALREADY_REMOVED = "This assignment was removed already."
ACKNOWLEDGED = "You have acknowledged this version already."
LAPSED = "This version is no longer in effect: it is not acknowledged now."
NOT_YET = "This version is not in effect yet: it is acknowledged from the day it takes effect."
NO_PASSWORD_TO_SIGN = (
    "Your account has no password to sign with, so this acknowledgement cannot be signed. Set a "
    "password on Change password first."
)

# Where a request stands on a day (request_status).
ACKNOWLEDGED_STATUS = "acknowledged"
WAITING = "waiting"
LATER = "later"
LAPSED_STATUS = "lapsed"
NO_LONGER = "no_longer"
STATUS_LABELS = {
    ACKNOWLEDGED_STATUS: "Acknowledged",
    WAITING: "Not yet acknowledged",
    LATER: "Asked from a later day",
    LAPSED_STATUS: "Lapsed",
    NO_LONGER: "No longer assigned",
}
STATUS_TONES = {
    ACKNOWLEDGED_STATUS: "success",
    WAITING: "warning",
    LATER: "info",
    LAPSED_STATUS: "neutral",
    NO_LONGER: "neutral",
}
# The order the reading page lists them in.
STATUS_ORDER = (WAITING, LATER, ACKNOWLEDGED_STATUS, LAPSED_STATUS, NO_LONGER)


def hold_audience():
    """Hold who is asked until the transaction ends (see the module docstring)."""
    if not connection.in_atomic_block:
        raise RuntimeError("Who is asked is held for a transaction; open one first.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [AUDIENCE_LOCK])


# ------------------------------------------------------------------------------ who is assigned


def active_assignments(document):
    return ReadingAssignment.objects.filter(document=document, removed_at__isnull=True)


def laboratory_members(laboratory_id):
    """Current team membership, regardless of how many teams a person belongs to."""
    return TeamMembership.objects.filter(team__laboratory_id=laboratory_id).order_by()


def reader_choices(accounts, document):
    if document is None or document.laboratory_id is None:
        return accounts
    return accounts.filter(pk__in=laboratory_members(document.laboratory_id).values("user_id"))


def assigned_people(document):
    """The ids of the staff accounts assigned now, including those temporarily unable to sign in."""
    from accounts.models import User

    return set(
        User.objects.filter(
            assigned_now(document.pk, OuterRef("pk")), client__isnull=True
        ).values_list("pk", flat=True)
    )


def assigned_now(document_ref, person_ref):
    """The same current assignments for delivery, standing and queues, including after a team
    moves. A team outside the document's laboratory no longer assigns anyone, even someone
    who also belongs to a team inside it."""
    from django.contrib.auth.models import Group

    deeper = OuterRef(person_ref) if isinstance(person_ref, F) else person_ref
    held = Group.objects.filter(user=deeper).values("name")
    memberships = TeamMembership.objects.filter(user_id=deeper).order_by()
    whole = Q(document__laboratory_id=None)
    assignments = ReadingAssignment.objects.filter(document=document_ref, removed_at__isnull=True)
    local = Q(document__laboratory_id__in=memberships.values("team__laboratory_id"))
    direct = Q(person_id=person_ref) | Q(role__in=held)
    through_team = Q(team__memberships__user_id=person_ref)
    team_here = Q(team__laboratory_id=F("document__laboratory_id"))
    # Keep the team join out of the role check. With a combined left join on
    # PostgreSQL 17.11, one reader's roles affected the next reader's status.
    return Exists(assignments.filter(direct & (whole | local))) | Exists(
        assignments.filter(through_team & (whole | team_here))
    )


def able_to_read(person_ref):
    """Whether the account is an active staff account with a laboratory role (an expression)."""
    from accounts.models import User

    return Exists(
        User.objects.filter(
            pk=person_ref, is_active=True, client__isnull=True, groups__name__in=ROLES
        )
    )


# ------------------------------------------------------------------------------ who is asked


def _chain(document, version):
    """The ids of the versions an acknowledgement stands for when `version` is asked: the versions
    it follows, while each version after them needs no new reading, back to the last one that
    needed reading (none when `version` itself needs reading)."""
    took_effect = list(
        Version.objects.filter(document=document, effective_from__isnull=False)
        .order_by("effective_from", "pk")
        .values_list("pk", "needs_reading")
    )
    ids = [pk for pk, _ in took_effect]
    needs = dict(took_effect)
    if version.pk not in needs:
        return []
    at = ids.index(version.pk)
    earlier = []
    while needs[ids[at]] is False and at > 0:
        at -= 1
        earlier.append(ids[at])
    return earlier


def _excused(document, version, people):
    """Of `people`, those not asked to read `version`: it needs no new reading and they have
    acknowledged a version it follows (_chain)."""
    earlier = _chain(document, version)
    if not earlier or not people:
        return set()
    return set(
        ReadingRequest.objects.filter(
            version_id__in=earlier, person_id__in=people, sign_off__isnull=False
        ).values_list("person_id", flat=True)
    )


READING_DELIVERY_REASON = "The person was asked to read an assigned version."


@history.change(reason_field=None, automatic_reason=READING_DELIVERY_REASON)
def _ask(actor, document, version, people, asked_on, because, reason=""):
    """Ask `people` to read `version` from `asked_on`, except those excused and those asked
    already, and record whom (with `reason`, when given). Returns the ids of the people asked."""
    people = set(people) - _excused(document, version, people)
    people -= set(
        ReadingRequest.objects.filter(version=version, person_id__in=people).values_list(
            "person_id", flat=True
        )
    )
    if not people:
        return []
    asked = sorted(people)
    # The audience lock serializes all writers of requests. Each request has its own history so
    # deliveries and later signatures can use their existing locks and readers see only theirs.
    requests = ReadingRequest.objects.bulk_create(
        [ReadingRequest(version=version, person_id=pk, asked_on=asked_on) for pk in asked]
    )
    for request in requests:
        history.track("document-reading", request, created=True)
    record_event(
        actor=actor,
        action="document.reading_asked",
        obj=document,
        after={
            "version": version.pk,
            "people": asked,
            "asked_on": asked_on.isoformat(),
            **because,
        },
        reason=reason or READING_DELIVERY_REASON,
    )
    return asked


def _versions_to_ask(document, today):
    """The version in effect on `today` and the one due to take effect later, if any."""
    found = [services.in_effect_version(document, today)]
    found.append(
        Version.objects.filter(
            document=document, state=VersionState.APPROVED, effective_from__gt=today
        )
        .order_by("effective_from", "pk")
        .first()
    )
    return [version for version in found if version is not None]


def ask_on_schedule(actor, document, version, reason=""):
    """Inside services.schedule_version, once the version has its effective date: ask everyone the
    document is assigned to now, from that day."""
    if document.retired_on is not None:
        return []
    hold_audience()
    return _ask(
        actor,
        document,
        version,
        assigned_people(document),
        version.effective_from,
        {"because": "effective"},
        reason,
    )


def _ask_assigned(actor, document, people, because, today, reason=""):
    """Ask `people` (assigned to `document`) to read the version in effect, from `today`, and the
    version due to take effect, from its day. Returns {version id: [people asked]}."""
    asked = {}
    if document.retired_on is not None:
        return asked
    for version in _versions_to_ask(document, today):
        day = max(today, version.effective_from)
        found = _ask(actor, document, version, people, day, because, reason)
        if found:
            asked[version.pk] = found
    return asked


def ask_team_member(actor, team, user):
    """Inside teams.services.add_member, once the membership is written and the team is held:
    ask the new member to read the documents assigned to the team, from what each document is when
    it is read. It holds the audience, so an assignment or an effective date set at the same moment
    sees the member or is seen; it does not hold the documents, which it reads one after another:
    a document retired, an assignment removed or a version acknowledged by the member at the same
    moment may be read before or after that change, document by document (the request then shows
    as it stands: lapsed, no longer assigned, or asked although an acknowledgement just excused
    them). The module's switch is not read: while it is off its pages are not shown, and the
    requests are there when it is switched on again."""
    hold_audience()
    today = services.laboratory_today()
    return _ask_members(actor, team, {user.pk}, today, joined=True)


def ask_moved_team(actor, team):
    """Called by teams.services.update_team with the region policy held exclusively. Existing
    requests stay intact. The new laboratory can bring assignments into effect for members."""
    hold_audience()
    people = set(
        team.memberships.filter(user__client__isnull=True).values_list("user_id", flat=True)
    )
    return _ask_members(actor, team, people, services.laboratory_today(), joined=False)


def _ask_members(actor, team, people, today, *, joined):
    """A new membership can activate an assignment by role or name at the laboratory too.
    Resolve all members of a moved team together, once per document, under the audience lock."""
    from accounts.models import User

    if not people:
        return {}
    holders = {}
    for user_id, role in User.groups.through.objects.filter(
        user_id__in=people, group__name__in=ROLES
    ).values_list("user_id", "group__name"):
        holders.setdefault(role, set()).add(user_id)
    scope = Q(document__laboratory_id=team.laboratory_id) & (
        Q(team=team) | Q(person_id__in=people) | Q(role__in=holders.keys())
    )
    if joined:
        scope |= Q(document__laboratory_id=None, team=team)
    targets = {}
    for document_id, person_id, role in ReadingAssignment.objects.filter(
        scope, removed_at__isnull=True
    ).values_list("document_id", "person_id", "role"):
        readers = holders[role] if role else ({person_id} if person_id else people)
        targets.setdefault(document_id, set()).update(readers)
    asked = {}
    for document in Document.objects.filter(pk__in=targets, retired_on__isnull=True).order_by("pk"):
        found = _ask_assigned(
            actor, document, targets[document.pk], {"because": "team", "team": team.pk}, today
        )
        if found:
            asked[document.pk] = found
    return asked


ROLE_GIVEN_WITHOUT_ACTOR = "Role given; no actor was recorded on the change"


def ask_role_holders(actor, people, roles, reason="", today=None):
    """Inside a change that gives the accounts `people` (ids) the roles `roles` (group names), once
    the role memberships are written: ask the staff accounts among them to read the documents
    assigned to any of the laboratory roles among those, as ask_team_member asks a new member, and
    with the same limits: it holds the audience, so an assignment or an effective date set at the
    same moment sees the role or is seen, and reads the documents one after another without holding
    them. `today` is the laboratory day the change read under the audience (read here when not
    given). The module's switch is not read. Returns {document id: {version id: [people asked]}}.

    Every change that writes a role membership through Django (the account's page, a new account,
    setup_lab, the demonstration seed) calls it (_on_roles_given), and takes the audience before
    it writes the membership. A change that holds an account's row more strongly than FOR NO KEY
    UPDATE before giving it a role must take the audience before that: the account's page does
    (accounts.admin.AccessRules._check_drawn)."""
    from accounts.models import User

    roles = [role for role in ROLES if role in set(roles)]
    people = set(people)
    if not roles or not people:
        return {}
    hold_audience()
    staff = set(
        User.objects.filter(pk__in=people, client__isnull=True).values_list("pk", flat=True)
    )
    named = {}
    for document_id, role in (
        ReadingAssignment.objects.filter(role__in=roles, removed_at__isnull=True)
        .order_by("document_id", "pk")
        .values_list("document_id", "role")
    ):
        named.setdefault(document_id, []).append(role)
    if not staff or not named:
        return {}
    by_laboratory = {}
    for user_id, laboratory_id in (
        TeamMembership.objects.filter(user_id__in=staff)
        .order_by()
        .values_list("user_id", "team__laboratory_id")
    ):
        by_laboratory.setdefault(laboratory_id, set()).add(user_id)
    today = today or services.laboratory_today()
    asked = {}
    for document in Document.objects.filter(pk__in=named, retired_on__isnull=True).order_by("pk"):
        readers = (
            staff if document.laboratory_id is None else by_laboratory.get(document.laboratory_id)
        )
        if not readers:
            continue
        found = _ask_assigned(
            actor,
            document,
            readers,
            {"because": "role", "roles": named[document.pk]},
            today,
            reason,
        )
        if found:
            asked[document.pk] = found
    return asked


def _given_roles(instance, reverse, pk_set):
    """The laboratory roles a change of User.groups names and the accounts it names (ids). The
    groups' names are read as stored, not as an instance loaded earlier has them, and their rows
    are held FOR SHARE until the transaction ends (accounts.setup.held_role_names): a rename on
    the role group page committed before is read, and one started now waits for this change, so
    whether a group is a role cannot change between the lock on who is asked and the request."""
    from accounts.setup import held_role_names

    if reverse:  # group.user_set
        groups, people = [instance.pk], set(pk_set)
    else:  # account.groups
        groups, people = list(pk_set), {instance.pk}
    return set(held_role_names(groups).values()).intersection(ROLES), people


def _on_roles_given(sender, instance, action, reverse, model, pk_set, **kwargs):
    """Roles given to accounts (User.groups, from either side). Before the memberships are
    written, the audience is held when a laboratory role is among the groups (_given_roles holds
    their names): every change that gives a role then takes it before its membership, as the
    account administration does (earlier still), so two changes giving one account one role never
    each hold what the other waits for. A group that is not a role takes no lock on who is asked.
    Once written: ask_role_holders, with one laboratory day for everyone the change names. The
    actor is the account's `changed_by` (the account administration sets it); without one, each
    account given the role, with a reason saying no actor was recorded (as desk.signals does)."""
    from accounts.models import User

    if action not in ("pre_add", "post_add") or not pk_set:
        return
    roles, people = _given_roles(instance, reverse, pk_set)
    if not roles:
        return
    hold_audience()
    if action == "pre_add":
        return
    today = services.laboratory_today()
    actor = getattr(instance, "changed_by", None)
    if actor is not None:
        ask_role_holders(actor, people, roles, today=today)
        return
    for person in User.objects.filter(pk__in=people).order_by("pk"):
        ask_role_holders(person, {person.pk}, roles, ROLE_GIVEN_WITHOUT_ACTOR, today)


def connect():
    from django.db.models.signals import m2m_changed

    from accounts.models import User

    m2m_changed.connect(_on_roles_given, sender=User.groups.through, dispatch_uid="documents-roles")


# ------------------------------------------------------------------------------ assignments


def target_name(assignment):
    """Who an assignment names, as the pages and the history show it now: the team's name, the
    role's label or the person's name."""
    if assignment.team_id:
        return assignment.team.name
    if assignment.role:
        return ROLE_LABELS.get(assignment.role, assignment.role)
    return signoffs.name_of(assignment.person)


def target_kind(assignment):
    """ "team", "role" or "person"."""
    return "team" if assignment.team_id else ("role" if assignment.role else "person")


def assign_refusal(document):
    """Why `document` cannot be assigned for reading now ("" when it can)."""
    return ASSIGN_RETIRED if document.retired_on is not None else ""


def _held_reader(person):
    """`person`'s account and roles, read and held, in this order, until the transaction ends, as
    an assignment of a ticket holds its assignee (desk.services._held_assignee): the account FOR
    NO KEY UPDATE, so a deactivation waits, and the role memberships FOR KEY SHARE, so removing
    one waits. Nothing is decided here (_eligible_reader)."""
    from accounts.models import User
    from accounts.roles import held_roles

    pk = getattr(person, "pk", person)
    if pk is None:
        return None, set()
    current = User.objects.select_for_update(no_key=True).filter(pk=pk).first()
    return current, (held_roles(current, mode="key share") if current is not None else set())


def _eligible_reader(held):
    """The account of `held` if it is an active staff account with a laboratory role."""
    current, roles = held
    if (
        current is None
        or not current.is_active
        or current.client_id is not None
        or not roles.intersection(ROLES)
    ):
        raise ValidationError({"person": "Choose an active staff account."})
    return current


def _held_team(team):
    """The team, held FOR SHARE and read under that lock, or None. FOR SHARE makes an edit of the
    team (its deactivation) and a member being added wait, and waits for them; it is taken before
    the document and hold_audience: a member being added holds the team FOR UPDATE and then waits
    for the audience, and the assignment's own reference to the team is checked only when it
    commits (Django's foreign keys are deferred), so the two wait for each other before either
    holds the document or the audience, never after."""
    pk = getattr(team, "pk", team)
    if pk is None or not share_lock(Team, [pk], mode="share"):
        return None
    return Team.objects.filter(pk=pk).first()


def _eligible_team(found):
    if found is None or not found.is_active:
        raise ValidationError({"team": "Choose an active team."})
    return found


def _assignment_payload(assignment, name):
    payload = {
        "assignment": assignment.pk,
        "person": assignment.person_id,
        "team": assignment.team_id,
        # As named at the change: the history shows it, whatever it is called later.
        "name": name,
    }
    if assignment.role:
        payload["role"] = assignment.role
    return payload


@transaction.atomic
@history.change
def assign(*, actor, document, expected_revision, team=None, person=None, role="", reason=""):
    """Assign `document` for reading to a team, a laboratory role or a person (one of them), and
    ask whoever that adds to read the version in effect and the version due to take effect.
    Returns (assignment, {version id: [people asked]})."""
    current = services._manager(actor)
    lock_enabled(services.MODULE)
    role = role or ""
    chosen = sum(1 for target in (team, person, role or None) if target is not None)
    if chosen != 1:
        # Said before the targets, the document or the audience are held (only the acting account
        # and the module's switch are held by now): one target, never a team and a person in two
        # orders.
        raise ValidationError(ASSIGN_ONE if chosen else ASSIGN_NONE)
    if role and role not in ROLES:
        raise ValidationError({"role": CHOOSE_ROLE})
    # Who is assigned, held before the document (see _held_team and _held_reader); decided below.
    # A role holds nothing: its name never changes, and someone given it at the same moment is
    # seen by the audience (ask_role_holders).
    held_team = _held_team(team) if team is not None else None
    held_reader = _held_reader(person) if person is not None else None
    document = services._locked(document)
    services._check_revision(document, expected_revision)
    refusal = assign_refusal(document)
    if refusal:
        raise ValidationError(refusal)
    reason = services._text(reason, "reason", "A reason", services.TEXT_LIMIT)
    if team is not None:
        team = _eligible_team(held_team)
        if document.laboratory_id is not None and team.laboratory_id != document.laboratory_id:
            raise ValidationError({"team": "Choose a team at this performing laboratory."})
        if active_assignments(document).filter(team=team).exists():
            raise ValidationError({"team": ASSIGNED_TEAM})
        name = team.name
        assignment = ReadingAssignment.objects.create(
            document=document, team=team, added_by=current
        )
    elif role:
        if active_assignments(document).filter(role=role).exists():
            raise ValidationError({"role": ASSIGNED_ROLE})
        name = ROLE_LABELS[role]
        assignment = ReadingAssignment.objects.create(
            document=document, role=role, added_by=current
        )
    else:
        person = _eligible_reader(held_reader)
        if document.laboratory_id is not None:
            # The acting account holds region policy against team moves. Hold membership
            # against removal too, using only memberships confirmed under the lock.
            memberships = laboratory_members(document.laboratory_id).filter(user=person)
            if not share_lock(
                TeamMembership, memberships.values_list("pk", flat=True), mode="key share"
            ):
                raise ValidationError(
                    {"person": "Choose a member of a team at this performing laboratory."}
                )
        if active_assignments(document).filter(person=person).exists():
            raise ValidationError({"person": ASSIGNED_PERSON})
        name = signoffs.name_of(person)
        assignment = ReadingAssignment.objects.create(
            document=document, person=person, added_by=current
        )
    services._advance(document)
    record_event(
        actor=current,
        action="document.reading_assigned",
        obj=document,
        after=_assignment_payload(assignment, name),
        reason=reason,
    )
    hold_audience()
    people = assigned_people(document)
    asked = _ask_assigned(
        current,
        document,
        people,
        {"because": "assigned", "assignment": assignment.pk},
        services.laboratory_today(),
        reason,
    )
    return assignment, asked


@transaction.atomic
@history.change
def remove_assignment(*, actor, document, assignment_id, reason, expected_revision):
    """Remove an assignment, with a reason. The requests already written stay as they are."""
    from django.utils import timezone

    current = services._manager(actor)
    lock_enabled(services.MODULE)
    document = services._locked(document)
    services._check_revision(document, expected_revision)
    assignment = (
        ReadingAssignment.objects.select_for_update(of=("self",))
        .filter(document=document, pk=assignment_id)
        .select_related("person", "team")
        .first()
        if assignment_id
        else None
    )
    if assignment is None:
        raise Http404("No such assignment.")
    if assignment.removed_at is not None:
        raise ValidationError(ALREADY_REMOVED)
    reason = services._text(reason, "reason", "A reason", services.TEXT_LIMIT)
    assignment.removed_at = timezone.now()
    assignment.removed_by = current
    assignment.removal_reason = reason
    assignment.save(update_fields=["removed_at", "removed_by", "removal_reason"])
    services._advance(document)
    name = target_name(assignment)
    record_event(
        actor=current,
        action="document.reading_unassigned",
        obj=document,
        before=_assignment_payload(assignment, name),
        reason=reason,
    )
    return assignment


# ------------------------------------------------------------------------------ acknowledging


def reading_facts(document, version):
    """What a person signs when they acknowledge: the document and the version as the page showed
    them, with the day it took effect and its file's checksum."""
    return {
        "document": services.document_facts(document),
        "version": {
            "id": version.pk,
            "label": version.label,
            "effective_from": (
                version.effective_from.isoformat() if version.effective_from else None
            ),
            "file": {
                "sha256": version.sha256,
                "size": version.size,
                "content_type": version.content_type,
            },
        },
    }


def acknowledge_refusal(request, version, today):
    """Why `request` cannot be acknowledged on `today` ("" when it can)."""
    if request.sign_off_id is not None:
        return ACKNOWLEDGED
    status = version.status(today)
    if status in ("scheduled",) or (status == "effective" and request.asked_on > today):
        return NOT_YET
    if status != "effective":
        return LAPSED
    return services.file_refusal(version)


@signing_attempt
@transaction.atomic
@history.change
def acknowledge(
    *,
    actor,
    document,
    version_id,
    reason="",
    proof=None,
    expected_revision=None,
    password_hash=None,
    shown_digest=None,
    request_ref="",
):
    """`actor` acknowledges their request to read version `version_id` of `document`, signing it
    (meaning Acknowledged) against the document revision and file the reader saw.
    `shown_digest` is services.digest_shown of reading_facts and the signer as the form showed
    them (None: not checked). Returns the request."""
    signer = hold_actor(actor)  # first: before anything else this change locks
    if signer is None:
        raise PermissionDenied(services.MANAGE_REFUSAL)
    lock_enabled(services.MODULE)
    pk = getattr(document, "pk", document)
    # Shared: acknowledgements go ahead side by side, and an effective date or a retirement set on
    # the document waits for them, as they wait for it.
    if not pk or not share_lock(Document, [pk]):
        raise Http404("No such document.")
    document = Document.objects.get(pk=pk)
    request = (
        # Only the request's row: the document stays held shared, as above.
        ReadingRequest.objects.select_for_update(of=("self",))
        .filter(version__document=document, version_id=version_id, person_id=signer.pk)
        .first()
        if version_id
        else None
    )
    if request is None:
        raise Http404("You are not asked to read this version.")
    version = Version.objects.get(pk=request.version_id)
    signer = services._signer_now(signer)  # after the last lock
    if not has_role(signer, *ROLES):
        raise PermissionDenied("You can no longer acknowledge documents.")
    if password_hash is not None and signer.password != password_hash:
        raise ValidationError({"confirm_password": services.PASSWORD_CHANGED})
    refusal = acknowledge_refusal(request, version, services.laboratory_today())
    if refusal:
        raise ValidationError(refusal)
    if proof is not None or expected_revision is not None:
        services._check_revision(document, expected_revision)
    facts = reading_facts(document, version)
    services._check_shown(shown_digest, facts, signer, proof=proof)
    history.track("document-reading", request)
    reason = services._text(reason, "reason", "A reason", services.TEXT_LIMIT)
    sign_off = signoffs.sign(
        signer=signer,
        meaning=SignOffMeaning.ACKNOWLEDGED,
        record_type=SIGNED_RECORD,
        record_id=request.pk,
        kind="document_reading",
        record_revision=document.revision,
        contributors=services.contributors(document, version),
        proof=proof,
        facts=facts,
        request_ref=request_ref,
    )
    # Acknowledged on the laboratory's day it is signed on: when midnight passed while this change
    # ran, the version is checked again on that day (the whole change is undone when it is no
    # longer in effect).
    refusal = acknowledge_refusal(request, version, services.day_of(sign_off.signed_at))
    if refusal:
        raise ValidationError(refusal)
    request.acknowledged_at = sign_off.signed_at
    request.sign_off = sign_off
    request.save(update_fields=["acknowledged_at", "sign_off"])
    record_event(
        actor=signer,
        action="document.reading_acknowledged",
        obj=request,
        reason=reason,
        after={
            "document": document.pk,
            "version": version.pk,
            "sign_off": sign_off.pk,
            "meaning": sign_off.meaning,
            "signer_roles": sign_off.signer_roles,
            "signed_at": sign_off.signed_at.isoformat(),
            "checksum": sign_off.checksum,
        },
    )
    return request


# ------------------------------------------------------------------------------ reads


def request_status(request, today):
    """Where `request` (annotated by with_standing) stands on `today`: a STATUS_* code."""
    version = request.version
    if request.sign_off_id is not None:
        return ACKNOWLEDGED_STATUS
    if version.retired_on is not None and version.retired_on <= today:
        return LAPSED_STATUS
    if not (request.is_assigned and request.can_read):
        return NO_LONGER
    if request.asked_on > today:
        return LATER
    return WAITING


def with_standing(requests):
    """Annotate reading requests with whether their document is assigned now to their person
    (is_assigned) and whether that person can read documents now (can_read)."""
    return requests.annotate(
        is_assigned=assigned_now(OuterRef("version__document_id"), OuterRef("person_id")),
        can_read=able_to_read(OuterRef("person_id")),
    )


def waiting_requests(requests, today):
    """Of the requests annotated by with_standing, those that still await acknowledgement."""
    return requests.filter(
        Q(version__retired_on__isnull=True) | Q(version__retired_on__gt=today),
        sign_off__isnull=True,
        version__state=VersionState.APPROVED,
        version__effective_from__lte=today,
        asked_on__lte=today,
        is_assigned=True,
        can_read=True,
    )


def to_read(user, today):
    """`user`'s requests on their To read list on `today` (see the module docstring)."""
    requests = with_standing(ReadingRequest.objects.filter(person=user))
    return waiting_requests(requests, today).select_related("version", "version__document")


def own_request(user, version):
    """`user`'s request to read `version`, or None."""
    return (
        with_standing(ReadingRequest.objects.filter(person=user, version=version))
        .select_related("version", "sign_off")
        .first()
    )


def version_requests(version, today, *, laboratory=None):
    """Every request to read `version`, each with status, status_label and status_tone on `today`,
    in the reading page's order: not yet acknowledged first, the longest waiting first, then by
    name."""
    rows = ReadingRequest.objects.filter(version=version)
    if laboratory is not None:
        rows = rows.filter(person_id__in=laboratory_members(laboratory.pk).values("user_id"))
    found = list(with_standing(rows).select_related("person", "sign_off", "version__document"))
    for request in found:
        request.status = request_status(request, today)
        request.status_label = STATUS_LABELS[request.status]
        request.status_tone = STATUS_TONES[request.status]
        request.sign_off_intact = (
            acknowledgement_intact(request) if request.sign_off_id is not None else None
        )
    found.sort(
        key=lambda r: (
            STATUS_ORDER.index(r.status),
            r.asked_on,
            (r.person.get_full_name() or r.person.username).casefold(),
            r.pk,
        )
    )
    return found


def counts(requests):
    """How many of `requests` (version_requests) stand at each status."""
    found = dict.fromkeys(STATUS_ORDER, 0)
    for request in requests:
        found[request.status] += 1
    return found


def overdue_since(request, today):
    """How many days `request` has waited on `today` (0 on the day it is asked)."""
    return max((today - request.asked_on) // timedelta(days=1), 0)


def acknowledgement_intact(request):
    facts = services.signature_facts(
        request.version,
        request.sign_off,
        "document_reading",
        SignOffMeaning.ACKNOWLEDGED,
        record_type=SIGNED_RECORD,
        record_id=request.pk,
    )
    return bool(
        facts
        and request.person_id == request.sign_off.signed_by_id
        and request.acknowledged_at == request.sign_off.signed_at
        and request.version.effective_from is not None
        and facts["version"].get("effective_from") == request.version.effective_from.isoformat()
    )
