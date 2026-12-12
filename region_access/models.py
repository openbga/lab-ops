"""Regional ticket access and the individual grants that administrators make."""

from django.conf import settings
from django.db import connection, models
from django.db.models import Q
from django.utils import timezone

from accounts import grant_ends

REGION_POLICY_LOCK = (19573, 0)


def hold_region_policy(*, exclusive=False, nowait=False):
    """Hold the switch and team laboratory assignments stable before taking account gates.

    An administrator switching the policy or moving a team takes the exclusive lock first.
    Account changes and work performed through an account share it. A job that cannot wait
    passes nowait and skips this attempt if the lock is busy.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("The region policy lock needs a transaction.")
    function = "pg_try_advisory_xact_lock" if nowait else "pg_advisory_xact_lock"
    if not exclusive:
        function += "_shared"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {function}(%s, %s)", list(REGION_POLICY_LOCK))
        return cursor.fetchone()[0] if nowait else True


class RegionPolicy(models.Model):
    """Off until the first change. Fresh and reset laboratories need no starter row."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    is_enabled = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(id=1), name="single_region_policy")]


def region_access_enabled():
    return RegionPolicy.objects.filter(pk=1, is_enabled=True).exists()


class RegionGrantQuerySet(models.QuerySet):
    def current(self):
        """Still on the account, even if its last day has passed."""
        return self.filter(revoked_at__isnull=True)

    def in_force(self):
        return self.current().filter(grant_ends.in_force())


class RegionGrant(models.Model):
    """A null region is an explicit grant of every region, including unplaced tickets."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="region_grants"
    )
    region = models.ForeignKey(
        "locations.Region", on_delete=models.PROTECT, null=True, blank=True, related_name="grants"
    )
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    granted_at = models.DateTimeField(default=timezone.now)
    ends_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )

    objects = RegionGrantQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "region"],
                condition=Q(revoked_at__isnull=True),
                nulls_distinct=False,
                name="region_grant_current",
            ),
            models.CheckConstraint(
                condition=(
                    Q(revoked_at__isnull=True, revoked_by__isnull=True)
                    | Q(revoked_at__isnull=False, revoked_by__isnull=False)
                ),
                name="region_grant_revocation",
            ),
        ]

    @property
    def region_name(self):
        return self.region.name if self.region_id is not None else "Every region"
