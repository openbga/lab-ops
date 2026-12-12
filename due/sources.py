"""Dated work is selected under the same grants as the lists it opens."""

from django.core.exceptions import PermissionDenied
from django.utils import timezone

from accounts.models import User
from accounts.roles import ROLES, roles_and_capabilities
from core.modules import states_for
from jobs.actor import is_system_account
from teams.models import Team

from . import access, people, quality, tickets
from .common import Scope, project


def teams_for(user, roles):
    teams = Team.objects.filter(is_active=True)
    if "supervisor" not in roles:
        teams = teams.filter(memberships__user=user, memberships__is_lead=True)
    return teams


def scope_for(user, *, now=None, team=None, supervising=False):
    if not getattr(user, "pk", None):
        raise PermissionDenied
    user = User.objects.filter(pk=user.pk, is_active=True, client_id=None).first()
    if user is None or is_system_account(user):
        raise PermissionDenied
    roles, capabilities = roles_and_capabilities(user)
    if not roles.intersection(ROLES) or (supervising and ("supervisor" not in roles or team)):
        raise PermissionDenied
    if team is not None:
        team = teams_for(user, roles).filter(pk=team.pk).first()
        if team is None:
            raise PermissionDenied
    now = now or timezone.now()
    return Scope(
        user,
        frozenset(roles),
        frozenset(capabilities),
        states_for(None),
        now,
        timezone.localdate(now, timezone.get_default_timezone()),
        team,
        supervising,
    )


def sources(scope):
    return tuple(
        source
        for adapter in (tickets, quality, people, access)
        for source in adapter.sources(scope)
    )


def filter_choices(scope):
    """Do not offer a register the reader cannot open, even when it has no work."""
    from nonconformance import indicators

    choices = {source.key: source for source in sources(scope)}
    if "indicator-review" in choices and not indicators.can_manage(scope.user):
        del choices["indicator-review"]
    return choices


def items(scope, *, overdue=False):
    return combine(scope, sources(scope), overdue=overdue)


def combine(scope, selected, *, overdue=False):
    first, *others = (project(source, scope, overdue=overdue) for source in selected)
    return first.union(*others, all=True)
