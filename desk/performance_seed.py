"""Eight complete weeks on the demonstration Technical team's desk, through the audited
services. The pickup clock runs around the clock even on holidays (service_levels.seed)."""

from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from locations.models import locations_enabled
from taxonomy.models import RequestCategory
from teams.models import Team

from .date_filters import laboratory_day_start
from .models import Channel, EntryKind, Status
from .services import change_status, create_request
from .story import TECH, happened_at


def seed_records(ctx):
    if not ctx.created.get("requests"):  # The story runs once, in an empty desk.
        return
    actor = User.objects.get(username=TECH)
    team = None if locations_enabled() else Team.objects.get(slug="technical")
    category = RequestCategory.objects.get(key="pickup")
    # The dashboard reads the application clock. ctx.day can be later for access grants.
    today = timezone.localdate(timezone=timezone.get_default_timezone())
    monday = today - timedelta(days=today.weekday())
    for index in range(8):
        day = monday - timedelta(weeks=8 - index) + timedelta(days=1)
        start = laboratory_day_start(day) + timedelta(hours=10)
        with happened_at(start):
            ticket = create_request(
                actor=actor,
                team=team,
                assignee=actor if team else None,
                category=category,
                subject=f"Collection window for route TEST-{index + 1:02}",
                first_entry_kind=EntryKind.NOTE,
                first_entry_body="Check the collection window with the courier.",
                channel=Channel.EMAIL if index in (1, 2, 5) else Channel.PHONE,
            )
        # First response at intake for a call, at resolution for an email. The final
        # confirmation can come after the one-day target. Some weeks need two corrections.
        steps = [(2, Status.RESOLVED), (3, Status.OPEN)]
        if index in (0, 3, 4):
            steps.extend([(4, Status.RESOLVED), (5, Status.OPEN)])
        last = 28 if index in (0, 2, 3, 6) else 8
        steps.extend([(last, Status.RESOLVED), (last + 1, Status.CLOSED)])
        for hours, status in steps:
            with happened_at(start + timedelta(hours=hours)):
                ticket = change_status(
                    actor=actor,
                    request=ticket,
                    expected_revision=ticket.revision,
                    status=status,
                    summary="Collection window confirmed." if status == Status.RESOLVED else "",
                    reason="The courier changed the route." if status == Status.OPEN else "",
                )
