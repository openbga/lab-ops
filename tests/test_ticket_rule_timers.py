"""Scheduled ticket rules driven by real desk changes and the ticket's own service clock."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connections
from django.utils import timezone

from desk import services as desk
from desk.models import EntryKind, Status
from jobs.runner import run
from routing import actor, engine, services, timers
from routing.models import Event, Outcome, RuleRun
from service_levels.jobs import notice_breaches
from service_levels.models import BusinessCalendar, Holiday, RequestClock, ServiceTarget
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership, ensure_default_team

pytestmark = pytest.mark.django_db
NY = ZoneInfo("America/New_York")
START = datetime(2026, 11, 20, 16, 30, tzinfo=NY)  # Friday


@pytest.fixture(autouse=True)
def frozen(monkeypatch, settings):
    settings.TIME_ZONE = "America/New_York"
    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
    monkeypatch.setattr(timezone, "now", lambda: START)

    def advance(minutes):
        now = START + timedelta(minutes=minutes)
        monkeypatch.setattr(timezone, "now", lambda: now)

    return advance


@pytest.fixture
def admin(staff):
    return staff("timer_admin", "admin")


@pytest.fixture
def open_ticket(admin):
    team = ensure_default_team()
    group = RequestCategory.objects.create(key="checks", name="Checks")
    category = RequestCategory.objects.create(key="pickup", name="Pickup", parent=group)

    def create(**kwargs):
        return desk.create_request(
            actor=admin,
            category=category,
            team=team,
            subject="Pickup time",
            first_entry_kind="note",
            first_entry_body="Synthetic request",
            channel="email",
            **kwargs,
        )

    return create


def rule(admin, state="open", minutes=60, business=False, target=None, **actions):
    return services.create_rule(
        actor=admin,
        name=actions.get("note", "Escalate"),
        reason="Synthetic test",
        event=Event.TARGET if target else Event.ELAPSED,
        timer={"target": target}
        if target
        else {"state": state, "minutes": minutes, "business": business},
        conditions=actions.pop("conditions", {"all": []}),
        **(actions or {"note": "Check this ticket."}),
    )


def status(admin, ticket, value):
    ticket.refresh_from_db()
    return desk.change_status(
        actor=admin,
        request=ticket,
        expected_revision=ticket.revision,
        status=value,
        summary="Resolved by phone.",
        reason="The clinic called.",
    )


def checked(minutes):
    return timers.ticket_rule_timers(START + timedelta(minutes=minutes))["ticket_rules"]


def test_no_timers_leaves_tickets_and_identity_alone(open_ticket, django_assert_num_queries):
    open_ticket()
    with django_assert_num_queries(1):
        assert checked(500) == 0
    assert actor.system_account_id() is None


def test_time_unassigned_counts_from_opening_and_each_release(admin, open_ticket, frozen):
    rule(admin, "unassigned", note="Find a volunteer.")
    ticket = open_ticket()
    team = Team.objects.create(slug="dispatch", name="Dispatch")
    TeamMembership.objects.create(team=team, user=admin)
    frozen(45)
    ticket = desk.assign(actor=admin, request=ticket, expected_revision=ticket.revision, team=team)
    assert checked(59) == 0
    assert checked(60) == 1
    assert checked(90) == 0
    ticket.refresh_from_db()
    frozen(95)
    ticket = desk.take(actor=admin, request=ticket, expected_revision=ticket.revision)
    assert checked(155) == 0
    frozen(160)
    desk.assign(actor=admin, request=ticket, expected_revision=ticket.revision, team=team)
    assert checked(219) == 0
    assert checked(220) == 1
    notes = ticket.entries.filter(kind=EntryKind.NOTE, author_id=actor.system_account_id())
    assert list(notes.values_list("body", flat=True)) == ["Find a volunteer."] * 2
    assert len(set(ticket.rule_runs.values_list("occurrence", flat=True))) == 2


def test_each_status_entry_has_its_own_pass_even_at_same_timestamp(admin, open_ticket):
    rule(admin, Status.WAITING_CLIENT, minutes=10)
    ticket = open_ticket()
    status(admin, ticket, Status.WAITING_CLIENT)
    assert checked(10) == 1
    status(admin, ticket, Status.OPEN)
    assert checked(10) == 0
    status(admin, ticket, Status.WAITING_CLIENT)
    assert checked(10) == 1
    assert checked(11) == 0
    status(admin, ticket, Status.RESOLVED)
    rule(admin, Status.RESOLVED)
    status(admin, ticket, Status.CLOSED)
    assert checked(999) == 0


def test_stop_survives_retirement_and_applies_only_to_this_entry(admin, open_ticket, frozen):
    first = rule(admin, stop=True, priority="high")
    second = rule(admin, note="Later rule")
    ticket = open_ticket()
    assert checked(60) == 1
    services.retire_rule(actor=admin, rule=first, expected_revision=1, reason="Trial ended.")
    assert checked(61) == 0
    assert not second.runs.exists()
    frozen(70)
    status(admin, ticket, Status.WAITING_CLIENT)
    frozen(90)
    status(admin, ticket, Status.OPEN)
    assert checked(149) == 0
    assert checked(150) == 1
    assert second.runs.get().noted


def test_unmatched_and_inactive_rules_do_not_stop_or_retry(admin, open_ticket):
    team = Team.objects.create(slug="overflow", name="Overflow")
    rule(admin, team=team, stop=True)
    Team.objects.filter(pk=team.pk).update(is_active=False)
    early = rule(
        admin,
        stop=True,
        note="Urgent",
        conditions={"all": [{"field": "priority", "op": "eq", "value": "urgent"}]},
    )
    rule(admin, priority="urgent")
    rule(admin, minutes=120, note="Later")
    ticket = open_ticket()
    assert checked(60) == 3
    assert list(ticket.rule_runs.order_by("pk").values_list("outcome", flat=True)) == [
        Outcome.INACTIVE,
        Outcome.UNMATCHED,
        Outcome.APPLIED,
    ]
    services.change_rule(
        actor=admin,
        rule=early,
        expected_revision=1,
        reason="Change wording",
        name="Changed",
        event=Event.ELAPSED,
        timer=early.current.timer,
        conditions={"all": []},
        note="New note",
    )
    assert checked(61) == 0
    assert checked(120) == 1
    assert not ticket.entries.filter(body="New note").exists()


def test_elapsed_time_counts_both_occurrences_of_a_repeated_hour(admin, open_ticket, monkeypatch):
    start = datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=0)
    monkeypatch.setattr(timezone, "now", lambda: start)
    rule(admin, minutes=60)
    open_ticket()
    assert timers.ticket_rule_timers(start.replace(fold=1)) == {"ticket_rules": 1}


def test_business_minutes_follow_ticket_hours_and_holidays(admin, open_ticket):
    hours = {day: [["09:00", "17:00"]] for day in ("mon", "tue", "fri")}
    calendar = BusinessCalendar.objects.create(name="Dispatch", hours=hours)
    Holiday.objects.create(calendar=calendar, date=START.date() + timedelta(days=3), name="Closed")
    target = ServiceTarget.objects.create(
        name="Weekdays", first_response_minutes=60, calendar=calendar
    )
    rule(admin, business=True)
    open_ticket()
    # An edit to the target alone does not switch the calendar on an existing ticket.
    ServiceTarget.objects.filter(pk=target.pk).update(calendar=None)
    end = datetime(2026, 11, 24, 9, 30, tzinfo=NY)
    assert timers.ticket_rule_timers(end - timedelta(seconds=1)) == {"ticket_rules": 0}
    assert timers.ticket_rule_timers(end) == {"ticket_rules": 1}
    assert timers.ticket_rule_timers(end + timedelta(days=5)) == {"ticket_rules": 0}


def test_business_minutes_need_a_target_but_it_may_run_around_the_clock(admin, open_ticket):
    rule(admin, business=True)
    without = open_ticket()
    ServiceTarget.objects.create(name="Always", first_response_minutes=90)
    around_the_clock = open_ticket()
    assert checked(60) == 1
    assert not without.rule_runs.exists()
    assert around_the_clock.rule_runs.get().matched


def test_passed_target_is_independent_of_notices_and_priority_recalculation(admin, open_ticket):
    ServiceTarget.objects.create(name="All", first_response_minutes=60, resolution_minutes=120)
    ServiceTarget.objects.create(
        name="High", priority="high", first_response_minutes=30, resolution_minutes=120
    )
    rule(admin, target="response", priority="high")
    rule(admin, target="resolution", note="Check delivery")
    ticket = open_ticket()
    assert checked(60) == 0
    [result] = run(only=["ticket_rule_timers"], now=START + timedelta(minutes=61))
    assert result.counts == {"ticket_rules": 1}
    ticket.refresh_from_db()
    assert ticket.priority == "high"
    assert ticket.clock.first_response_minutes == 30
    assert notice_breaches(now=START + timedelta(minutes=62))["breaches"] == 1
    assert checked(120) == 0
    assert checked(121) == 1
    assert checked(122) == 0


def test_met_and_paused_targets_wait_and_resolution_runs_once_per_reopening(admin, open_ticket):
    ServiceTarget.objects.create(name="All", first_response_minutes=10, resolution_minutes=60)
    rule(admin, target="response")
    rule(admin, target="resolution")
    ticket = open_ticket()
    desk.add_entry(
        actor=admin,
        request=ticket,
        kind="reply",
        body="We can help.",
        new_status=Status.WAITING_CLIENT,
        expected_revision=ticket.revision,
    )
    assert checked(100) == 0
    status(admin, ticket, Status.OPEN)
    assert checked(100) == 1
    status(admin, ticket, Status.RESOLVED)
    assert checked(100) == 0
    status(admin, ticket, Status.OPEN)
    assert checked(100) == 1
    assert checked(100) == 0
    assert ticket.rule_runs.count() == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("lock_clock", [False, True])
def test_busy_ticket_or_clock_waits_without_blocking_later_pages(
    admin, open_ticket, monkeypatch, lock_clock
):
    monkeypatch.setattr(timers, "BATCH", 1)
    ServiceTarget.objects.create(name="All", resolution_minutes=20)
    rule(admin, target="resolution")
    first, second = open_ticket(), open_ticket()
    locked = RequestClock.objects.get(request=first) if lock_clock else first
    other = connections.create_connection("default")
    try:
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute(
                f"SELECT id FROM {locked._meta.db_table} WHERE id = %s FOR UPDATE", [locked.pk]
            )
        assert timers.ticket_rule_timers(START + timedelta(hours=1)) == {
            "busy": 1,
            "ticket_rules": 1,
        }
        assert RuleRun.objects.get().request_id == second.pk
    finally:
        other.close()
    assert checked(61) == 1
    assert first.rule_runs.count() == 1


def test_busy_during_actions_rolls_back_the_whole_pass(admin, open_ticket, monkeypatch):
    rule(admin, priority="urgent", note="Check with the team")
    ticket = open_ticket()
    apply = timers.actions.fire_timed

    def busy(**kwargs):
        apply(**kwargs)
        raise engine.Busy("Team busy.")

    monkeypatch.setattr(timers.actions, "fire_timed", busy)
    assert timers.ticket_rule_timers(START + timedelta(hours=1)) == {"busy": 1, "ticket_rules": 0}
    ticket.refresh_from_db()
    assert ticket.priority == "normal"
    assert not ticket.rule_runs.exists()
    assert not ticket.entries.filter(body="Check with the team").exists()


def test_simultaneous_timers_keep_order_and_original_values_and_stop_independently(
    admin, open_ticket, django_assert_num_queries
):
    ServiceTarget.objects.create(name="First response", first_response_minutes=30)
    first = rule(admin, priority="high", stop=True)
    skipped = rule(admin, note="Already handled")
    second = rule(
        admin,
        target="response",
        note="Call back",
        conditions={"all": [{"field": "priority", "op": "eq", "value": "normal"}]},
    )
    last = rule(admin, "unassigned", note="Arrange pickup", priority="urgent")
    ticket = open_ticket()
    assert checked(60) == 3
    assert list(ticket.rule_runs.order_by("pk").values_list("rule_id", flat=True)) == [
        first.pk,
        second.pk,
        last.pk,
    ]
    assert not skipped.runs.exists()
    ticket.refresh_from_db()
    assert ticket.priority == "urgent"
    # Listing published timers and an empty shortlist. No completed ticket locked again.
    with django_assert_num_queries(2):
        assert checked(61) == 0
    assert list(
        ticket.entries.filter(kind="note", author_id=actor.system_account_id())
        .order_by("pk")
        .values_list("body", flat=True)
    ) == ["Call back", "Arrange pickup"]


def test_rechecks_the_ticket_and_running_clock_after_candidate_selection(
    admin, open_ticket, monkeypatch
):
    ServiceTarget.objects.create(name="Response", first_response_minutes=10)
    rule(admin, target="response")
    rule(admin, Status.OPEN)
    ticket = open_ticket()
    original = timers._run_ticket

    def before_lock(pk, now):
        desk.add_entry(
            actor=admin,
            request=ticket,
            expected_revision=ticket.revision,
            kind="reply",
            body="Is this the right time?",
            new_status=Status.WAITING_CLIENT,
        )
        return original(pk, now)

    monkeypatch.setattr(timers, "_run_ticket", before_lock)
    assert checked(80) == 0
    assert not ticket.rule_runs.exists()
    ticket.refresh_from_db()
    assert ticket.status == Status.WAITING_CLIENT


def test_alternative_timers_preserve_each_occurrence_and_coalesce_overlapping_waits(
    admin, open_ticket
):
    ServiceTarget.objects.create(name="First response", first_response_minutes=30)
    rule(
        admin,
        triggers=[
            {"event": "priority"},
            {"event": "target", "timer": {"target": "response"}},
            {"event": "elapsed", "timer": {"state": "open", "minutes": 10, "business": False}},
            {"event": "elapsed", "timer": {"state": "open", "minutes": 20, "business": False}},
        ],
        note="Review the ticket.",
    )
    ticket = open_ticket()
    assert checked(9) == 0
    assert checked(31) == 2
    assert checked(90) == 0
    assert set(ticket.rule_runs.values_list("event", "occurrence")) == {
        (Event.TARGET, "response:opened"),
        (Event.ELAPSED, "open:opened"),
    }
    assert ticket.entries.filter(body="Review the ticket.").count() == 2
