"""Synthetic setup and review examples for the demonstration seed."""

from datetime import timedelta
from unittest.mock import patch

from django.db.models import DateTimeField, Value
from django.utils import timezone

from accounts.models import User
from accounts.roles import EMERGENCY_CAPABILITY, has_capability
from core.change_reasons import save_reason
from desk import emergency, services
from desk.models import Channel, EmergencyAccess, EmergencyKind, EmergencyReason, EntryKind
from desk.selectors import staff_requests
from desk.story import EMERGENCY_HOLDER
from jobs import outbox
from jobs.models import Notice, NoticeStatus
from nonconformance.seed import happened_at
from taxonomy.models import RequestCategory
from teams.models import Team
from teams.services import can_manage_teams, create_team

TEAM_NAME = "Example intake cover"
EXPLANATION = "The on-call colleague needed to confirm the location of an urgent example ticket."


def seed_setup(ctx):
    """These cases use the configuration established by the rest of the story."""


def seed_records(ctx):
    if not ctx.fresh_demo or not ctx.created.get("requests"):
        return
    admin = User.objects.get(username="demo_admin")
    if not can_manage_teams(admin):
        return
    for text in ("Corrected a transcription.", "Clarified the scope of the review."):
        save_reason(actor=admin, text=text)
    _seed_empty_team(admin)
    _seed_emergency_review_queue(admin)


def _seed_empty_team(admin):
    if Team.objects.filter(name__iexact=TEAM_NAME).exists():
        return
    category = RequestCategory.objects.filter(key="pickup", is_active=True).first()
    if category is None or not category.parent.is_active:
        return
    team = create_team(actor=admin, name=TEAM_NAME, description="Example routing team.")
    services.create_request(
        actor=admin,
        team=team,
        category=category,
        subject="Confirm next pickup for Example intake",
        channel=Channel.PHONE,
        first_entry_kind=EntryKind.NOTE,
        first_entry_body="Confirm the pickup time and assign an intake contact.",
    )


def _seed_emergency_review_queue(admin):
    actor = User.objects.get(username=EMERGENCY_HOLDER)
    if not has_capability(actor, EMERGENCY_CAPABILITY):
        return
    if EmergencyAccess.objects.filter(user=actor, explanation=EXPLANATION).exists():
        return
    ticket = (
        staff_requests(admin)
        .filter(category__is_restricted=True)
        .exclude(pk__in=staff_requests(actor).values("pk"))
        .order_by("pk")
        .first()
    )
    if ticket is None:
        return

    # Simulate a closed delivery failure using the actual outbox. Every attempt reaches a
    # transport that fails locally. The normal post-commit dispatch skips the final notices.
    started = timezone.now() - timedelta(days=2)
    with (
        happened_at(started),
        patch.object(emergency, "TransactionTime", return_value=Value(started, DateTimeField())),
        patch.object(outbox, "mail_enabled", return_value=True),
        patch.object(outbox.EmailMessage, "send", side_effect=TimeoutError),
    ):
        use = emergency.start(
            actor=actor,
            ticket_id=ticket.pk,
            kind=EmergencyKind.RESTRICTED_TICKET,
            reason=EmergencyReason.OTHER,
            explanation=EXPLANATION,
        )
        notices = Notice.objects.filter(topic=emergency.TOPIC, object_id=use.pk)
        for notice in notices:
            for _ in range(outbox.MAX_ATTEMPTS):
                if outbox.attempt(notice.pk, now=notice.next_attempt_at) != "retrying":
                    break
                notice.refresh_from_db(fields=["next_attempt_at"])

        if (
            not notices
            or notices.exclude(
                status=NoticeStatus.FAILED,
                attempts=outbox.MAX_ATTEMPTS,
                last_error=TimeoutError.__name__,
            ).exists()
        ):
            raise RuntimeError(
                "The synthetic emergency notices did not record the expected failure."
            )
