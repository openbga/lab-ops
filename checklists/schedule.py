"""Generate eligible dates in order without advancing a second, mutable schedule cursor."""

from datetime import timedelta

from django.db import OperationalError, transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from core import history
from core.modules import ModuleOff, is_enabled, lock_enabled
from documents.services import add_months
from jobs.actor import system_account
from jobs.locks import is_lock_unavailable

from .history import RUN_FAMILY
from .models import ChecklistRun, ChecklistTemplate, Frequency
from .selectors import MODULE
from .services import created

BATCH_SIZE = 100
PER_TEMPLATE = 10


def _next_due(template, last):
    if last is None:
        return template.first_due_on
    if template.frequency == Frequency.MONTHLY:
        # Always add to the anchor so a short month never changes later dates.
        anchor = template.first_due_on
        months = (last.year - anchor.year) * 12 + last.month - anchor.month + 1
        return add_months(anchor, months)
    return last + timedelta(days=7 if template.frequency == Frequency.WEEKLY else 1)


@transaction.atomic
@history.change
def _generate(template_id, today, limit):
    lock_enabled(MODULE)
    template = (
        ChecklistTemplate.objects.select_for_update(nowait=True)
        .filter(pk=template_id, retired_at=None)
        .first()
    )
    if template is None:
        return 0

    # Read again after acquiring the same lock used for retirement and insertions.
    last = template.runs.order_by("-due_on").values_list("due_on", flat=True).first()
    count = 0
    actor = None
    while count < limit and (last is None or last < today):
        due = _next_due(template, last)
        if due > today:
            break
        actor = actor or system_account(nowait=True)
        if actor is None:
            return None
        run = ChecklistRun.objects.create(template=template, due_on=due, created_by=actor)
        created(actor, run, RUN_FAMILY, "run_created")
        last = due
        count += 1
    return count


def generate_runs(now=None):
    """Defer busy schedules and any dates beyond the batch until the next invocation."""
    counts = {"created": 0, "busy": 0}
    if not is_enabled(MODULE):
        return counts
    today = timezone.localdate(now, timezone=timezone.get_default_timezone())
    last = ChecklistRun.objects.filter(template=OuterRef("pk")).order_by("-due_on")
    schedules = (
        ChecklistTemplate.objects.filter(retired_at=None, first_due_on__lte=today)
        .only("first_due_on", "frequency")
        .annotate(last=Subquery(last.values("due_on")[:1]))
        # Give schedules without a run the first turn. After that, rotate by
        # the most recently inserted run so an old backlog cannot starve others.
        .order_by(Subquery(last.values("pk")[:1]).asc(nulls_first=True), "pk")
    )
    for template in schedules.iterator(chunk_size=BATCH_SIZE):
        if template.last and (template.last >= today or _next_due(template, template.last) > today):
            continue
        try:
            limit = min(PER_TEMPLATE, BATCH_SIZE - counts["created"])
            count = _generate(template.pk, today, limit)
        except ModuleOff:
            break
        except OperationalError as exc:
            if not is_lock_unavailable(exc):
                raise
            counts["busy"] += 1
            continue
        if count is None:
            # First creation of the shared scheduled account is busy.
            counts["busy"] += 1
            break
        counts["created"] += count
        if counts["created"] == BATCH_SIZE:
            break
    return counts
