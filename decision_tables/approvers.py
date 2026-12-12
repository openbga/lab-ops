"""Form-local approver lookups and setup checks. A hit preserves the configured
recipients, even after a deactivation. Ticket actions check current eligibility.
"""

from collections import defaultdict
from functools import cache

from django.contrib.postgres.expressions import ArraySubquery
from django.core.exceptions import ValidationError
from django.db import OperationalError, transaction
from django.db.models import Exists, OuterRef, Q

from accounts.acting import try_hold_access
from accounts.models import User
from core.ids import ascii_digits
from core.lookups import role_holders
from desk.selectors import patient_grant
from jobs.locks import is_lock_unavailable, share_lock
from region_access.models import RegionGrant, region_access_enabled
from region_access.scope import policy_off
from teams.models import Team, TeamMembership

from .matching import matching_rows
from .models import DecisionTable, DecisionTableRecipient, DecisionTableRow, DecisionTableVersion

OUTPUTS = ("approvers", "approver_team")
BUSY = "Approver access is changing. Try again."
INVALID = "Choose a published approval table for this ticket form in your directory."


def lookup(version, facts):
    """One indexed lookup, including named users. Never resolve against the latest version."""
    if not version.outputs or not set(version.outputs).issubset(OUTPUTS):
        raise ValidationError("Choose an approval table.")
    names = DecisionTableRecipient.objects.filter(row_id=OuterRef("pk")).order_by("user_id")
    rows = matching_rows(version, facts).annotate(
        _approver_ids=ArraySubquery(names.values("user_id"))
    )
    try:
        return rows.select_related("team").get()
    except DecisionTableRow.DoesNotExist:
        return None


def available_tables(actor, template):
    from .services import _admin, restricted_versions

    hidden = restricted_versions(_admin(actor), DecisionTableVersion.objects.all())
    return DecisionTable.objects.filter(
        template_id=template.pk,
        purpose=DecisionTable.Purpose.APPROVERS,
        current_version__isnull=False,
    ).exclude(current_version__in=hidden)


@transaction.atomic
def validate_table(*, actor, template, table):
    """Recheck the current publication under the setup caller's form and rules locks."""
    from .importing import check_rows

    current = (
        available_tables(actor, template)
        .select_related("current_version", "template__category__parent")
        .filter(pk=getattr(table, "pk", None))
        .first()
    )
    if current is None or not isinstance(table, DecisionTable):
        raise ValidationError(INVALID)
    version = current.current_version
    rows = list(version.rows.order_by("number").values_list("cells", "tokens"))
    parsed = check_rows(
        version.columns + version.outputs,
        [cells for cells, _ in rows],
        actor=actor,
        template=current.template,
        locking=True,
    )
    if parsed.number_columns != version.number_columns or any(
        row.tokens != tokens for row, (_, tokens) in zip(parsed.rows, rows, strict=True)
    ):
        raise ValidationError("A field type changed. Check and import a new table version.")
    return current


def _default_team(template):
    return (
        template.category.default_team_id
        or Team.objects.filter(is_default=True).values_list("pk", flat=True).first()
    )


def _staff(template, default):
    staff = role_holders()
    if template.category.is_restricted:
        allowed = Q(groups__name__in=("supervisor", "admin"))
        if default is not None:
            allowed |= Q(team_memberships__team_id=default)
        staff = staff.filter(allowed)
        if template.category.preset == "privacy":
            staff = staff.filter(patient_grant(OuterRef("pk")))
    return staff


def eligible_users(template):
    """Restricted forms must cover every placement. For ordinary forms the runtime
    checks each selected recipient against the actual ticket's location and team policy."""
    if not template.category.is_restricted:
        return role_holders()
    global_grant = RegionGrant.objects.in_force().filter(user_id=OuterRef("pk"), region=None)
    return _staff(template, _default_team(template)).filter(policy_off() | Exists(global_grant))


def eligible_teams(template):
    teams = Team.objects.filter(is_active=True)
    members = TeamMembership.objects.filter(team_id=OuterRef("pk"), user_id__in=role_holders())
    if template.category.is_restricted:
        teams = teams.filter(pk=_default_team(template)).exclude(
            Exists(members.exclude(user_id__in=eligible_users(template)))
        )
    return teams.filter(Exists(members))


@transaction.atomic
def validate_recipients(template, people, team_id):
    """Validate one direct step. The caller already holds the form."""
    if any(type(pk) is not int or not 0 < pk < 2**63 for pk in people) or (
        team_id is not None and (type(team_id) is not int or not 0 < team_id < 2**63)
    ):
        raise ValidationError("Choose active staff or a staffed team.")
    row = DecisionTableRow(team_id=team_id, cells={})
    row._approver_ids = sorted(people)
    validate_rows(template, [row], locking=True)


def parse_ids(number, cells):
    codes = cells.get("approvers", "").split()
    if not all(
        ascii_digits(code) and not code.startswith("0") and int(code) < 2**63 for code in codes
    ):
        raise ValidationError(f"Row {number}, approvers needs space-separated staff IDs.")
    ids = sorted(map(int, codes))
    if len(ids) != len(set(ids)):
        raise ValidationError(f"Row {number}, list each staff ID only once.")
    if "approvers" in cells:
        cells["approvers"] = " ".join(map(str, ids))
    return ids


def _hold(model, ids):
    try:
        with transaction.atomic():
            share_lock(model, ids, nowait=True)
    except OperationalError as exc:
        if not is_lock_unavailable(exc):
            raise
        raise ValidationError(BUSY) from exc


def _recipients(template, rows, *, locking=False):
    """Read the directory once for the whole file. Reject any unproved restricted
    destination. Country alone cannot prove a ticket's recorded region."""
    restricted = template.category.is_restricted
    default = _default_team(template) if restricted else None
    teams = {row.team_id for row in rows if row.team_id is not None}
    people = {pk for row in rows for pk in row.approver_ids}
    memberships = TeamMembership.objects.filter(team_id__in=teams, team__is_active=True)
    if locking:
        # A team lock prevents additions. Read memberships again after taking the
        # gates, as a removal may have committed between the two statements.
        _hold(Team, teams | {default})
        if restricted and default != _default_team(template):
            raise ValidationError(BUSY)
        people.update(memberships.values_list("user_id", flat=True))
        if not try_hold_access(people):
            raise ValidationError(BUSY)
        _hold(User, people)

    members = defaultdict(set)
    for team, person in memberships.values_list("team_id", "user_id"):
        members[team].add(person)
        people.add(person)
    active = set(_staff(template, default).filter(pk__in=people).values_list("pk", flat=True))
    placed = restricted and region_access_enabled()
    grants, labs = defaultdict(set), defaultdict(set)
    if placed:
        for person, region in (
            RegionGrant.objects.in_force()
            .filter(user_id__in=active)
            .values_list("user_id", "region_id")
        ):
            grants[person].add(str(region) if region else None)
        for person, lab in TeamMembership.objects.filter(user_id__in=active).values_list(
            "user_id", "team__laboratory_id"
        ):
            labs[person].add(str(lab))

    def covers(pk, region, lab):
        return pk in active and (
            not placed or None in grants[pk] or region in grants[pk] or lab in labs[pk]
        )

    @cache
    def team_scope(team, region, lab):
        if not team or (restricted and team != default):
            return False, False
        current = members[team] & active
        authorized = sum(covers(pk, region, lab) for pk in current)
        return authorized > 0, authorized == len(current)

    for row in rows:
        region, lab = row.cells.get("region", ""), row.cells.get("laboratory", "")
        staffed, all_members = team_scope(row.team_id, region, lab)
        valid = sum(covers(pk, region, lab) for pk in row.approver_ids)
        yield (
            row,
            staffed or valid > 0,
            ((not row.team_id or (staffed and all_members)) and valid == len(row.approver_ids)),
        )


def validate_rows(template, rows, *, locking):
    for row, staffed, valid in _recipients(template, rows, locking=locking):
        if not staffed or not valid:
            prefix = f"Row {row.number}. " if row.number else ""
            raise ValidationError(
                prefix
                + "Choose active staff or a staffed team with access to this category and location."
            )


def has_approver(template, row):
    return next(_recipients(template, [row]))[1]


def has_unstaffed_rows(table):
    """Report an exception without revealing any input or account identifiers."""
    names = DecisionTableRecipient.objects.filter(row_id=OuterRef("pk"))
    rows = list(
        table.current_version.rows.only("team_id", "cells").annotate(
            _approver_ids=ArraySubquery(names.values("user_id"))
        )
    )
    return any(not staffed for _, staffed, _ in _recipients(table.template, rows))
