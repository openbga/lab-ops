"""Schedule from the Due page's authorized work, then check it again at delivery."""

from collections import Counter, defaultdict
from datetime import timedelta
from itertools import batched

from django.core.exceptions import PermissionDenied
from django.db import OperationalError, connection, transaction
from django.db.models import Case, Exists, F, IntegerField, OuterRef, Q, TextField, Value, When
from django.db.models.functions import Cast, ExtractDay, Greatest
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from accounts.directory import human_accounts
from accounts.models import User
from accounts.roles import ROLES
from clients.models import Client
from core.audit import record_event
from core.models import LabModule, UserPreference
from desk import notifications
from desk.models import ServiceRequest
from jobs import outbox
from jobs.actor import system_account
from jobs.locks import is_lock_unavailable, share_lock
from taxonomy.models import RequestCategory
from teams.models import Team

from .common import project
from .models import Reminder, ReminderPolicy
from .sources import scope_for, sources

TOPIC = "due.work"
BATCH = 50


def _recipients():
    off = UserPreference.objects.filter(
        user_id=OuterRef("pk"), key=notifications.OPT_OUT_KEY, value=False
    )
    roles = User.groups.through.objects.filter(user_id=OuterRef("pk"))
    # Try named supervisors before administrators. The first with access gets
    # the single escalation, including for work without a personal assignment.
    return (
        human_accounts(User.objects.filter(is_active=True, client_id=None))
        .exclude(email="")
        .filter(~Exists(off), Exists(roles.filter(group__name__in=ROLES)))
        .annotate(supervisor=Exists(roles.filter(group__name="supervisor")))
        .order_by("-supervisor", "pk")
        .only("pk")
    )


def _scheduled(source, scope, policy):
    rows = project(source, scope, overdue=scope.supervising)
    if source.reminder_owner is not None:
        rows = rows.filter(**{source.reminder_owner: scope.user.pk})
    today = source.today if source.today is not None else Value(scope.today)
    if not scope.supervising:
        rows = rows.filter(deadline__lte=today + timedelta(days=policy.ahead_days))
    due = F("deadline")
    if source.late_day is not None:
        # A planned audit starts on one day but becomes late only after its end date.
        due = Case(When(late=True, then=source.late_day), default=due)
    rows = rows.annotate(_date=due)
    if scope.supervising:
        return rows.annotate(_period=Value(0))
    # Integer division on PostgreSQL gives the latest interval, even after a
    # long outage. A start date with no late state gets just the first notice.
    elapsed = Cast(ExtractDay(today - F("_date")), IntegerField())
    intervals = (Greatest(elapsed, 1) - 1) / policy.repeat_days
    return rows.annotate(
        _period=Case(When(late=True, then=1 + intervals * policy.repeat_days), default=0)
    )


def _reminder_sources(scope):
    for source in sources(scope):
        if source.native_reminders or (scope.supervising and source.reminder_owner is not None):
            continue
        yield source


def _pending(scope, policy):
    """Stream scoped work once and check reminder history in bounded batches.

    Compare the projected dates directly. A date can already contain nested
    queries (the last review of the current version of a document).
    """
    queries = [
        _scheduled(source, scope, policy).values_list(
            "kind", "identity", "_date", "_period", Cast("pk", TextField())
        )
        for source in _reminder_sources(scope)
    ]
    if not queries:
        return
    candidates = queries[0].union(*queries[1:], all=True)
    history = Reminder.objects.filter(owner_id=None if scope.supervising else scope.user.pk)
    for group in batched(candidates.iterator(chunk_size=BATCH), BATCH, strict=False):
        match = Q()
        for kind, identity, date, day, _ in group:
            match |= Q(kind=kind, identity=identity, deadline=date, day__gte=day)
        recorded = set(history.filter(match).values_list("kind", "identity", "deadline").distinct())
        pending = [
            (kind, pk)
            for kind, identity, date, _, pk in group
            if (kind, identity, date) not in recorded
        ]
        if pending:
            yield scope, pending


def _hold_review_settings(kinds):
    # New signatures move these dates without updating the row in the list.
    # A change to signing independence can also take a document out of the list.
    from audit_review import access_reviews, reviews
    from core.signing_policy import POLICY_LOCK

    locks = {
        "access-review": access_reviews.SIGNING_LOCK,
        "activity-review": reviews.SIGNING_LOCK,
        "document-review": POLICY_LOCK,
    }
    for key in locks.keys() & kinds:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock_shared(%s, %s)", locks[key])
            if not cursor.fetchone()[0]:
                raise outbox.BusyRecipient
    if "activity-review" in kinds:
        share_lock(reviews.ReviewSchedule, [1], nowait=True)


def _hold_scope(user, supervising, now, kinds):
    notifications.hold_staff_recipient(user.pk)
    if not notifications.try_hold_notice_settings([user.pk]):
        raise outbox.BusyRecipient
    share_lock(User, [user.pk], nowait=True)
    share_lock(LabModule, LabModule.objects.values_list("pk", flat=True), nowait=True)
    _hold_review_settings(kinds)
    scope = scope_for(user, now=now, supervising=supervising)
    if not scope.user.email or not notifications.wants_notices(scope.user):
        return None
    return scope


def _hold_work(source, ids):
    model = source.rows.model
    share_lock(model, ids, nowait=True)
    work = model.objects.filter(pk__in=ids)
    if source.key in ("ticket-task", "privacy-request"):
        tickets = share_lock(ServiceRequest, work.values_list("ticket_id", flat=True), nowait=True)
        categories = work.filter(ticket_id__in=tickets).values_list(
            "ticket__category_id", flat=True
        )
        share_lock(RequestCategory, categories, nowait=True)
        if source.key == "ticket-task":
            share_lock(Team, work.values_list("team_id", flat=True), nowait=True)
    elif source.key == "agreement-review":
        # The agreement lock holds its assignment. The client lock holds its region and sites.
        share_lock(Client, work.values_list("client_id", flat=True), nowait=True)
    elif source.key == "onboarding-step":
        from checklists.onboarding.models import OnboardingRun

        # Cancellation closes the parent without editing the steps. Changes to the
        # client and site addresses also hold the parent organization.
        share_lock(OnboardingRun, work.values_list("run_id", flat=True), nowait=True)
        share_lock(Client, work.values_list("run__client_id", flat=True), nowait=True)
    elif source.key == "checklist-run":
        # Assignments are immutable. The run lock covers signing and cancellation,
        # and the recipient access gate covers membership changes.
        share_lock(Team, work.values_list("template__team_id", flat=True), nowait=True)
    elif source.key == "personnel-credential":
        from training.personnel.models import PersonnelFile

        # The person's status and current supervisor decide who may see the date.
        people = share_lock(User, work.values_list("person_id", flat=True), nowait=True)
        memberships = User.groups.through.objects.filter(user_id__in=people)
        share_lock(User.groups.through, memberships.values_list("pk", flat=True), nowait=True)
        assignments = PersonnelFile.objects.filter(person_id__in=people)
        share_lock(PersonnelFile, assignments.values_list("pk", flat=True), nowait=True)
    elif source.key == "document-reading":
        from documents.models import Document

        share_lock(Document, work.values_list("version__document_id", flat=True), nowait=True)
    elif source.key == "finding-response":
        from internal_audits.models import Audit

        share_lock(Audit, work.values_list("audit_id", flat=True), nowait=True)
    elif source.key == "capa-extension":
        from nonconformance.models import Capa

        share_lock(Capa, work.values_list("action__capa_id", flat=True), nowait=True)


def _event(supervising):
    return "due_overdue" if supervising else "due_reminder"


@transaction.atomic
def _record(batch, scope, policy, actor):
    share_lock(ReminderPolicy, [1], nowait=True)
    if not ReminderPolicy.objects.filter(revision=policy.revision).exists():
        return 0
    groups = defaultdict(list)
    for kind, pk in batch:
        groups[kind].append(pk)
    current = _hold_scope(scope.user, scope.supervising, scope.now, groups.keys())
    if current is None:
        return 0
    share_lock(User, [actor.pk], mode="key share", nowait=True)
    count = 0
    for source in _reminder_sources(current):
        if source.key not in groups:
            continue
        ids = [source.rows.model._meta.pk.to_python(pk) for pk in groups[source.key]]
        _hold_work(source, ids)
        rows = _scheduled(source, current, policy).filter(pk__in=ids)
        for row in rows.values("identity", "_date", "_period"):
            marker, created = Reminder.objects.get_or_create(
                kind=source.key,
                identity=row["identity"],
                deadline=row["_date"],
                day=row["_period"],
                owner=None if current.supervising else current.user,
            )
            if not created:
                continue
            notice = outbox.record(
                recipient=current.user,
                topic=TOPIC,
                object_id=marker.pk,
                reference="Due work",
                events=[_event(current.supervising)],
            )
            record_event(
                actor=actor,
                action="due.escalated" if current.supervising else "due.reminded",
                obj=marker,
                after={"notice_id": notice.pk},
            )
            count += 1
    return count


def _batches(policy, now):
    for user in _recipients().iterator(chunk_size=BATCH):
        try:
            personal = scope_for(user, now=now)
            scopes = [personal]
            if "supervisor" in personal.roles:
                scopes.append(scope_for(user, now=now, supervising=True))
            for scope in scopes:
                yield from _pending(scope, policy)
        except PermissionDenied, Http404:
            # Access or a module was withdrawn during selection.
            continue


def notice_reminders(now=None):
    counts = Counter(due_reminders=0, due_escalations=0, notices=0)
    policy = ReminderPolicy.objects.filter(pk=1).first()
    if not policy or not policy.enabled:
        return dict(counts)
    actor = None
    for scope, batch in _batches(policy, now or timezone.now()):
        actor = actor or system_account(nowait=True)
        if actor is None:
            counts["busy"] += 1
            continue
        try:
            count = _record(batch, scope, policy, actor)
        except PermissionDenied, Http404:
            continue
        except (OperationalError, outbox.BusyRecipient) as exc:
            if not isinstance(exc, outbox.BusyRecipient) and not is_lock_unavailable(exc):
                raise
            counts["busy"] += 1
        else:
            counts["due_escalations" if scope.supervising else "due_reminders"] += count
            counts["notices"] += count
    return dict(counts)


def prepare(notice):
    """The destination is the authorized list. No work or person data travels by email."""
    marker = Reminder.objects.get(pk=notice.object_id)
    supervising = marker.owner_id is None
    if not supervising and marker.owner_id != notice.recipient_id:
        return None
    if notice.events != [_event(supervising)]:
        return None
    share_lock(ReminderPolicy, [1], nowait=True)
    policy = ReminderPolicy.objects.filter(pk=1).first()
    if not policy or not policy.enabled:
        return None
    try:
        scope = _hold_scope(notice.recipient, supervising, timezone.now(), {marker.kind})
        if scope is None:
            return None
        source = next(
            (source for source in _reminder_sources(scope) if source.key == marker.kind), None
        )
        if source is None:
            return None
        rows = _scheduled(source, scope, policy).filter(
            identity=marker.identity, _date=marker.deadline, _period=marker.day
        )
        ids = list(rows.values_list("pk", flat=True))
        _hold_work(source, ids)
        if not rows.filter(pk__in=ids).exists():
            return None
    except PermissionDenied, Http404:
        return None
    query = {"scope": "oversight", "overdue": "1"} if supervising else None
    link = notifications.sign_in_url(reverse("due:work", query=query))
    subject = "Work is overdue" if supervising else "Due work reminder"
    return outbox.Prepared(
        to=scope.user.email,
        subject=subject,
        body=f"{notifications.lab_name()}\n\n{subject}. Sign in to review the Due list.\n{link}\n",
        event=_event(supervising),
    )
