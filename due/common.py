"""One projection of each module's open work, without copying any records."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from functools import cached_property

from django.db.models import (
    BooleanField,
    Case,
    CharField,
    DateTimeField,
    F,
    Q,
    QuerySet,
    TextField,
    Value,
    When,
)
from django.db.models.functions import Cast, Concat, Greatest, Length, LPad

from accounts.directory import human_accounts
from accounts.models import User
from accounts.roles import ROLES
from teams.models import Team


@dataclass(frozen=True)
class Scope:
    user: User
    roles: frozenset
    capabilities: frozenset
    modules: dict
    now: datetime
    today: date
    team: Team | None = None
    supervising: bool = False

    @cached_property
    def owners(self):
        """Named assignments to the person, or active staff in the selected team.

        For team work each adapter still checks the reader's access to those assignments.
        """
        if self.team is None:
            return [self.user.pk]
        return (
            human_accounts(
                User.objects.filter(
                    is_active=True,
                    client_id=None,
                    groups__name__in=ROLES,
                    team_memberships__team=self.team,
                    team_memberships__team__is_active=True,
                )
            )
            .order_by()
            .values_list("pk", flat=True)
        )


@dataclass(frozen=True, kw_only=True)
class Source:
    key: str
    label: str
    rows: QuerySet
    day: object
    url: Callable[[str, str], str]
    identity: str = "pk"
    target: str = "pk"
    reference: object = "pk"
    instant: object = None
    late: object = None
    late_day: object = None
    today: object = None
    date_label: str = "Due"
    native_reminders: bool = False
    # When set, only this assignee gets notices and the item has no escalation.
    reminder_owner: str | None = None


def register_number(prefix, field):
    """Pad small row IDs and never truncate identifiers above six digits."""
    key = Cast(field, CharField())
    return Concat(Value(prefix), LPad(key, Greatest(Length(key), Value(6)), Value("0")))


def _field(value):
    return F(value) if isinstance(value, str) else value


def project(source, scope, *, overdue=False):
    """Stable names and SQL types across every branch of the union.

    Restrict to dated rows first. Use the native late test where the source has a
    clock, a local calendar, or a start date with no deadline.
    """
    rows = source.rows.order_by().alias(_due_day=_field(source.day)).filter(_due_day__isnull=False)
    late = source.late if source.late is not None else Q(_due_day__lt=scope.today)
    if overdue:
        rows = rows.filter(late)
    # Capture references to native fields before shadowing names such as kind and number.
    return (
        rows.values("pk")
        .annotate(
            identity=Cast(_field(source.identity), TextField()),
            destination=Cast(_field(source.target), TextField()),
            number=Cast(_field(source.reference), TextField()),
            deadline=F("_due_day"),
            moment=_field(source.instant)
            if source.instant is not None
            else Value(None, output_field=DateTimeField()),
            late=Case(When(late, then=True), default=False, output_field=BooleanField()),
            kind=Value(source.key, output_field=TextField()),
        )
        .values("kind", "identity", "destination", "number", "deadline", "moment", "late")
    )
