"""Personal ticket subscriptions and explicit mentions. Neither grants ticket access."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, F, OuterRef

from accounts.acting import acting_change, try_hold_access
from accounts.directory import human_accounts
from accounts.models import User
from core.audit import record_event
from core.models import UserPreference
from jobs.actor import is_system_account

from . import notifications
from .follow_models import NoteMention, TicketFollow
from .models import EntryKind, ServiceRequest
from .selectors import reads_ticket


def _readers(ticket):
    """Fresh ordinary access for each account, even if the ticket has since moved."""
    return human_accounts(User.objects.filter(reads_ticket(pk=ticket.pk)))


def mention_recipients(actor, ticket):
    """Staff picker, including the author’s own access in the lookup statement."""
    readers = _readers(ticket)
    return readers.filter(Exists(readers.filter(pk=actor.pk))).exclude(pk=actor.pk)


def describe_mentions(actor, ticket, entries):
    """Show mentions on internal notes while both people still have ordinary access."""
    notes = {entry.pk: entry for entry in entries if entry.kind == EntryKind.NOTE}
    if not notes:
        return
    readers = _readers(ticket)
    mentions = (
        NoteMention.objects.filter(
            Exists(readers.filter(pk=actor.pk)),
            entry__request=ticket,
            entry_id__in=notes,
            user__in=readers,
        )
        .select_related("user")
        .order_by("entry_id", "user__last_name", "user__first_name", "user__username")
    )
    for note in notes.values():
        note.mentioned_staff = []
    for mention in mentions:
        notes[mention.entry_id].mentioned_staff.append(mention.user)


def follow_state(actor, ticket):
    """Return the choice and version in a single authorized read. Zero means never followed."""
    state = (
        _readers(ticket)
        .filter(pk=actor.pk)
        .annotate(
            choice=TicketFollow.objects.filter(ticket=ticket, user=actor).values("following"),
            version=TicketFollow.objects.filter(ticket=ticket, user=actor).values("version"),
        )
        .values_list("choice", "version")
        .first()
    )
    if state is None:
        raise ServiceRequest.DoesNotExist
    return bool(state[0]), state[1] or 0


@acting_change
def set_following(*, actor, ticket, following, expected_version):
    """Serialize with ticket changes and notice delivery without touching the ticket revision."""
    from .services import locked_staff_request

    ticket, actor = locked_staff_request(actor, ticket.pk, hold_category=True)
    if is_system_account(actor):
        raise PermissionDenied
    choice = TicketFollow.objects.filter(ticket=ticket, user=actor).first()
    version = choice.version if choice else 0
    if (
        version != expected_version
        or not isinstance(following, bool)
        or following == bool(choice and choice.following)
    ):
        raise ValidationError("Your follow setting changed. Reload the ticket and try again.")
    if choice is None:
        choice = TicketFollow(ticket=ticket, user=actor)
    choice.following = following
    choice.version = version + 1
    choice.save()
    record_event(
        actor=actor,
        action="request.followed" if following else "request.unfollowed",
        obj=ticket,
        before={"following": not following, "version": version},
        after={"following": following, "version": choice.version},
    )
    return choice


def _followers(ticket, actor_id):
    """Choose once for this change. Every delivery also rechecks access and the preference."""
    opted_out = UserPreference.objects.filter(
        user_id=OuterRef("pk"), key=notifications.OPT_OUT_KEY, value=False
    )
    return (
        _readers(ticket)
        .filter(~Exists(opted_out), ticket_follows__ticket=ticket, ticket_follows__following=True)
        .exclude(pk=actor_id)
        .exclude(email="")
        .annotate(follow_version=F("ticket_follows__version"))
        .order_by("pk")
    )


def _record_mentions(actor, ticket, entry, mention_ids):
    """Run inside add_entry after any ticket rules, so the final placement governs access."""
    user_ids = set(mention_ids)
    if any(type(pk) is not int or not 0 < pk < 2**63 for pk in user_ids):
        raise ValidationError({"mentions": "Choose colleagues who can read this ticket."})
    # The ticket is already locked. Waiting for a colleague's gate here could deadlock
    # with a team removal releasing that colleague's assignments.
    if not try_hold_access(user_ids):
        raise ValidationError({"mentions": "A colleague’s access is changing. Try again."})
    users = list(mention_recipients(actor, ticket).filter(pk__in=user_ids).order_by("pk"))
    if len(users) != len(user_ids):
        raise ValidationError({"mentions": "Choose colleagues who can read this ticket."})
    NoteMention.objects.bulk_create([NoteMention(entry=entry, user=user) for user in users])
    record_event(
        actor=actor,
        action="entry.mentioned",
        obj=entry,
        after={"user_ids": sorted(user_ids)},
    )
    for user in users:
        if user.email and notifications.wants_notices(user):
            notifications.mentioned(ticket, user, entry)
