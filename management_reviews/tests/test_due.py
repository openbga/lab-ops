"""Due follows the assigned person and never transfers access to the meeting."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from due import quality
from due.sources import combine, scope_for
from region_access.models import RegionPolicy
from teams.models import Team, TeamMembership

from .. import services

pytestmark = pytest.mark.django_db


def pending(user, **kwargs):
    scope = scope_for(user, **kwargs)
    selected = tuple(quality.sources(scope))
    return list(combine(scope, selected)) if selected else []


def test_due_authorizes_the_current_assignment_and_supervisory_scope(
    module_on, lead, admin, tech, make_user
):
    today = timezone.localdate(timezone=timezone.get_default_timezone())
    yesterday = today - timedelta(days=1)
    review = services.create_review(
        actor=lead,
        title="Example meeting",
        held_on=yesterday,
        starts_on=yesterday,
        ends_on=yesterday,
        participants="Service team",
        minutes="Reviewed directory responsibilities.",
        decisions="Assign a deputy.",
    )
    action = services.add_action(
        actor=lead,
        review=review,
        expected_revision=review.revision,
        owner=tech,
        description="Review dispatch list",
        due_on=yesterday,
    )
    team = Team.objects.create(name="Dispatch", slug="dispatch")
    manager = make_user("team_lead", "technical")
    TeamMembership.objects.create(team=team, user=tech)
    TeamMembership.objects.create(team=team, user=manager, is_lead=True)

    [item] = pending(tech)
    assert (item["number"], item["deadline"], item["late"]) == (action.number, yesterday, True)
    assert review.title not in str(item)
    assert pending(lead) == pending(manager, team=team) == []
    assert pending(lead, team=team) == pending(admin, supervising=True) == [item]
    source = next(s for s in quality.sources(scope_for(tech)) if s.key == "management-action")
    assert source.url(item["identity"], item["destination"]) == reverse(
        "management_reviews:action-detail", args=[action.pk]
    )

    action = services.update_action(
        actor=lead,
        action=action,
        expected_revision=action.revision,
        description=action.description,
        due_on=today,
        owner=manager,
        reason="The team lead will take this action.",
    )
    assert not pending(tech)
    [current] = pending(manager)
    assert not current["late"]
    RegionPolicy.objects.create(is_enabled=True)
    assert not pending(lead, team=team) and not pending(admin, supervising=True)
    assert pending(manager) == [current]
    module_on.is_enabled = False
    module_on.save()
    assert not pending(manager)
    module_on.is_enabled = True
    module_on.save()
    services.complete_action(
        actor=manager,
        action=action,
        expected_revision=action.revision,
        outcome="Directory checked.",
    )
    assert not pending(manager)
