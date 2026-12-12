"""Read one snapshot of the laboratory's signatures, including disabled modules."""

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from time import monotonic

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from accounts.models import User
from accounts.roles import require_role
from audit_review import access_reviews, reviews
from audit_review.models import AccessReview, Review
from jobs.models import SignatureCheckState
from region_access.scope import unrestricted_regions

from . import signoffs
from .concurrency import one_reading
from .models import SignOff

JOB_NAME = "check_signatures"
DEFAULT_TIMEOUT = 30
STALE_AFTER = timedelta(minutes=30)
CHUNK_SIZE = 50
SAMPLE_LIMIT = 10

LABELS = {
    "sign_offs": "Sign-offs",
    "legacy_audit": "Historical audit reviews",
    "legacy_access": "Historical access reviews",
    "linked_audit": "Linked audit reviews",
    "linked_access": "Linked access reviews",
}
PROBLEMS = {
    "timeout": "The check ran out of time.",
    "database": "The check could not finish reading the database.",
}


class ScanTimedOut(Exception):
    pass


class IncompleteSignatureCheck(Exception):
    """The scheduled job could not check the entire snapshot."""


@dataclass
class GroupResult:
    label: str
    checked: int = 0
    mismatches: int = 0
    mismatch_ids: list[int] = field(default_factory=list)

    def check(self, row, intact):
        try:
            valid = intact(row)
        except (
            AttributeError,
            LookupError,
            ObjectDoesNotExist,
            OverflowError,
            RecursionError,
            TypeError,
            ValueError,
        ):
            # A malformed payload or missing related row is a discrepancy, even when other rows
            # in this table still check out. Never publish the exception or signed values.
            valid = False
        self.checked += 1
        if valid:
            return
        self.mismatches += 1
        if len(self.mismatch_ids) < SAMPLE_LIMIT:
            self.mismatch_ids.append(row.pk)


@dataclass
class ScanResult:
    finished_at: datetime
    groups: dict[str, GroupResult]
    problem: str = ""

    @property
    def checked(self):
        return sum(group.checked for group in self.groups.values())

    @property
    def mismatches(self):
        return sum(group.mismatches for group in self.groups.values())

    def snapshot(self):
        return {
            "finished_at": self.finished_at.isoformat(),
            "groups": {key: asdict(group) for key, group in self.groups.items()},
            "problem": self.problem,
        }

    @classmethod
    def from_snapshot(cls, snapshot):
        return cls(
            finished_at=datetime.fromisoformat(snapshot["finished_at"]),
            groups={
                key: GroupResult(**snapshot["groups"][key])
                for key in LABELS
                if key in snapshot["groups"]
            },
            problem=snapshot["problem"],
        )


def _access_intact(review):
    # Bound even a row with unexpectedly many children. The signing form and service accept at
    # most MOST_GRANTS. Check the original order and pass the same list to the review adapter.
    items = list(review.items.order_by("position")[: access_reviews.MOST_GRANTS + 1])
    return len(items) <= access_reviews.MOST_GRANTS and access_reviews.intact(review, items=items)


def _check_groups(groups, deadline):
    def rows(queryset):
        for row in queryset.order_by("pk").iterator(chunk_size=CHUNK_SIZE):
            if monotonic() >= deadline:
                raise ScanTimedOut
            yield row

    for sign_off in rows(SignOff.objects.all()):
        groups["sign_offs"].check(sign_off, signoffs.intact)
    for review in rows(Review.objects.select_related("sign_off")):
        key = "linked_audit" if review.sign_off_id is not None else "legacy_audit"
        groups[key].check(review, reviews.intact)
    for review in rows(AccessReview.objects.select_related("sign_off")):
        key = "linked_access" if review.sign_off_id is not None else "legacy_access"
        groups[key].check(review, _access_intact)
    if monotonic() >= deadline:
        raise ScanTimedOut


def scan_signatures(*, timeout=DEFAULT_TIMEOUT):
    """Check all rows visible in one reading. Bound time, the read batch and sample size.

    The report distinguishes a completed scan with discrepancies from a scan interrupted by a
    timeout or a database error. An interrupted scan retains the rows checked before it stopped.
    """
    if timeout <= 0:
        raise ValueError("The check time limit must be positive.")
    deadline = monotonic() + timeout
    groups = {key: GroupResult(label) for key, label in LABELS.items()}
    problem = ""
    try:
        with one_reading(), transaction.atomic():
            # Bound DB waits as well as row-by-row work. The savepoint keeps a canceled query
            # from aborting a caller's transaction. Restore the caller's setting on success.
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT setting::integer FROM pg_settings WHERE name = 'statement_timeout'"
                )
                previous_timeout = cursor.fetchone()[0]  # PostgreSQL reports it in milliseconds.
                budget = min(5_000, max(1, int(timeout * 1000)))
                statement_timeout = f"{min(previous_timeout or budget, budget)}ms"
                cursor.execute(
                    "SELECT set_config('statement_timeout', %s, true)", [statement_timeout]
                )
            _check_groups(groups, deadline)
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('statement_timeout', %s, true)", [f"{previous_timeout}ms"]
                )
    except ScanTimedOut:
        problem = "timeout"
    except DatabaseError as error:
        problem = "timeout" if getattr(error.__cause__, "sqlstate", None) == "57014" else "database"
    return ScanResult(timezone.now(), groups, problem)


def scheduled_check(*, now=None):
    """Store both the latest attempt and the last full check under the runner's advisory lock."""
    result = scan_signatures()
    snapshot = result.snapshot()
    updates = {"last_attempt": snapshot}
    if not result.problem:
        updates["last_completed"] = snapshot
    SignatureCheckState.objects.update_or_create(pk=1, defaults=updates)
    if result.problem:
        raise IncompleteSignatureCheck
    return {
        "signatures_checked": result.checked,
        "signature_discrepancies": result.mismatches,
    }


@dataclass(frozen=True)
class IntegrityStatus:
    restricted: bool = False
    completed: ScanResult | None = None
    interrupted: ScanResult | None = None
    interruption: str = ""
    stale: bool = False


def signature_integrity_status(viewer, *, now=None):
    """The latest available result for Security settings. Reading this never starts a scan."""
    require_role(viewer, "admin")
    if not User.objects.filter(unrestricted_regions(viewer), pk=viewer.pk).exists():
        return IntegrityStatus(restricted=True)
    state = SignatureCheckState.objects.filter(pk=1).first()
    if state is None:
        return IntegrityStatus()
    completed = ScanResult.from_snapshot(state.last_completed) if state.last_completed else None
    attempt = ScanResult.from_snapshot(state.last_attempt) if state.last_attempt else None
    return IntegrityStatus(
        completed=completed,
        interrupted=attempt if attempt and attempt.problem else None,
        interruption=PROBLEMS.get(attempt.problem, "") if attempt else "",
        stale=completed is not None
        and (now or timezone.now()) - completed.finished_at > STALE_AFTER,
    )
