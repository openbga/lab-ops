"""Follow current desk assignments, deadlines and privacy revisions."""

# ruff: noqa: F811 - shared fixtures
from datetime import UTC, date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from approvals import workflow
from approvals.tests.test_runtime import details, step, waiting
from core import modules
from due import tickets
from due.common import project
from due.sources import scope_for
from locations.models import PerformingLaboratory
from privacy import services
from privacy.tests.test_services import _change, _register, case  # noqa: F401
from region_access.models import RegionPolicy
from request_forms.tests.conftest import (  # noqa: F401
    admin,
    agent,
    catalog,
    group,
    logistics,
    make_user,
    pickup,
    pickup_category,
)
from request_forms.tests.test_values import staff_raise
from teams.models import TeamMembership
from ticket_tasks.tests.test_services import add, finish

pytestmark = pytest.mark.django_db


def rows(user, key, *, overdue=False, **options):
    scope = scope_for(user, **options)
    return [
        row
        for source in tickets.sources(scope)
        if source.key == key
        for row in project(source, scope, overdue=overdue)
    ]


def test_current_decision_uses_exact_time_and_native_reminders(pickup, agent, admin):
    step(pickup, 1, admin, target_hours=3)
    step(pickup, 2, admin)
    ticket = staff_raise(agent, pickup, {"count": 1})
    ask = waiting(ticket)
    source = next(s for s in tickets.sources(scope_for(admin)) if s.key == "approval")
    assert source.native_reminders
    assert not rows(agent, "approval")
    for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago"):
        with timezone.override(zone):
            [item] = rows(admin, "approval", now=ask.due_at)
            assert item["deadline"] == timezone.localdate(
                ask.due_at, timezone.get_default_timezone()
            )
    assert item["moment"] == ask.due_at and not item["late"]
    assert item["number"] == ticket.number
    assert source.url(item["identity"], item["destination"]) == (
        reverse("desk:request-detail", args=[ticket.pk]) + "#approvals-heading"
    )
    later = ask.due_at + timedelta(seconds=1)
    assert rows(admin, "approval", team=ticket.team, now=later, overdue=True)
    TeamMembership.objects.create(user=agent, team=ticket.team, is_lead=True)
    assert rows(agent, "approval", team=ticket.team)
    assert not rows(agent, "approval")
    workflow.decide(**details(ticket, admin), outcome="approved")
    assert waiting(ticket).due_at is None
    assert not rows(admin, "approval")


def test_task_lab_day_assignment_and_team_only_work(pickup, admin, agent, logistics):
    membership = TeamMembership.objects.create(user=agent, team=logistics)
    ticket = staff_raise(admin, pickup, {"count": 1})
    ticket.laboratory = PerformingLaboratory.objects.create(
        code="WEST", name="Western", timezone="America/Los_Angeles"
    )
    ticket.save(update_fields=["laboratory"])
    day = date(2026, 12, 11)
    undated = add(ticket, admin, logistics, assignee=agent)
    shared = add(undated.ticket, admin, logistics, due_date=day)
    named = add(shared.ticket, admin, logistics, assignee=agent, due_date=day)
    midnight = datetime(2026, 12, 12, 8, tzinfo=UTC)
    scope = scope_for(agent, now=midnight - timedelta(seconds=1))
    source = next(s for s in tickets.sources(scope) if s.key == "ticket-task")
    [item] = project(source, scope).annotate(local_today=source.today)
    assert item["local_today"] == day
    assert item["identity"] == str(named.pk) and not item["late"]
    assert rows(agent, "ticket-task", now=midnight, overdue=True)
    team = rows(admin, "ticket-task", team=logistics)
    assert {row["identity"] for row in team} == {str(named.pk), str(shared.pk)}
    membership.delete()
    assert not rows(agent, "ticket-task")
    finish(named, admin, outcome="done", result="Checked")
    [remaining] = rows(admin, "ticket-task", supervising=True)
    assert remaining["identity"] == str(shared.pk)
    RegionPolicy.objects.create(is_enabled=True)
    assert not rows(admin, "ticket-task", supervising=True)


def test_privacy_follows_current_deadline_until_notification(case):
    case.ticket.assignee = case.actor
    case.ticket.save(update_fields=["assignee"])
    registered = _register(case)
    [item] = rows(case.actor, "privacy-request")
    assert item["deadline"] == registered.due_on
    revised = registered.due_on + timedelta(days=2)
    services.extend_request(**_change(case, 1), extended_to=revised, extension_reason="Review")
    services.decide_request(**_change(case, 2), decision="Decision recorded")
    [updated] = rows(case.actor, "privacy-request")
    assert updated["deadline"] == revised
    assert updated["identity"] == item["identity"]
    services.notify_request(**_change(case, 3), notified_on=case.today)
    assert not rows(case.actor, "privacy-request", supervising=True)


def test_privacy_requires_ordinary_access_and_enabled_module(case):
    _register(case)
    assert not rows(case.actor, "privacy-request")
    assert rows(case.actor, "privacy-request", team=case.ticket.team)
    assert not rows(case.admin, "privacy-request", supervising=True)
    assert rows(case.actor, "privacy-request", supervising=True)
    region = RegionPolicy.objects.create(is_enabled=True)
    assert not rows(case.actor, "privacy-request", supervising=True)
    region.delete()
    modules.set_enabled(
        actor=case.admin, key="privacy", enabled=False, expected_revision=1, reason="Pause"
    )
    assert not rows(case.actor, "privacy-request", team=case.ticket.team)
