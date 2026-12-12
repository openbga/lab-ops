"""The desk's monthly tables and the complete grouped readings used for CSV."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.utils import timezone

from clients.models import Client
from desk.models import Channel, EntryKind, ServiceRequest, Status
from desk.reporting import PAGE_SIZE, REPORT_SLUGS, DeskReports
from desk.story import happened_at
from locations.models import PerformingLaboratory
from region_access.models import RegionPolicy
from service_levels.models import ServiceTarget
from teams.models import Team
from work_time.models import TimeEntry

from .test_contract import new_request
from .test_performance import move

pytestmark = pytest.mark.django_db
MONTH = date(2026, 11, 1)
START = datetime(2026, 11, 1, 4, tzinfo=UTC)
END = datetime(2026, 12, 1, 5, tzinfo=UTC)
HOUR = timedelta(hours=1)
TICK = timedelta(microseconds=1)


@pytest.fixture(autouse=True)
def deployment(settings):
    settings.TIME_ZONE = "America/New_York"


@pytest.fixture
def supervisor(make_user):
    return make_user("supervisor", "supervisor")


@pytest.fixture
def create(supervisor, category, accessioning):
    def ticket(at=START, **values):
        values.setdefault("team", accessioning)
        values.setdefault("channel", Channel.EMAIL)
        kind = values.pop("category", category)
        with happened_at(at):
            return new_request(supervisor, kind, **values)

    return ticket


def tables(user, now=END):
    reader = DeskReports(user, now=now)
    return {t.slug: t for t in reader.tables(reader.month(MONTH))}


def test_empty_month_and_configured_dates(supervisor):
    with timezone.override("Asia/Tokyo"):
        reader = DeskReports(supervisor, now=END - TICK)
        period = reader.month(MONTH)
        assert period.start == MONTH and period.end == date(2026, 11, 30) and period.current
        with pytest.raises(ValueError):
            reader.month(date(2026, 12, 1))
        with pytest.raises(ValueError):
            reader.month(date(2026, 11, 2))
        with pytest.raises(KeyError):
            reader.export(period, "unknown")
        reports = tables(supervisor)
    assert tuple(reports) == REPORT_SLUGS
    for report in reports.values():
        if report.total is not None:
            assert report.total == report.group_count == 0
            assert not report.rows
    assert reports["client-service"].rows == ()
    assert reports["targets"].rows == (("First response", 0, 0, 0), ("Resolution", 0, 0, None))
    assert reports["elapsed"].rows == (
        ("First response", 0, None, None),
        ("Resolution", 0, None, None),
    )
    assert reports["complaints"].rows == (("Opened", 0), ("Closed", 0))


def test_grouped_counts_and_elapsed_at_month_boundaries(create, supervisor, clinic, category):
    create(START - TICK)
    ticket = create(client=clinic)
    move(ticket, START + 25 * HOUR + TICK)
    create(END - TICK, channel=Channel.PHONE)
    create(END)
    with timezone.override("Asia/Tokyo"):
        reports = tables(supervisor)
    assert reports["tickets-team"].rows == (("Accessioning", 2),)
    assert reports["tickets-channel"].rows == (("Email", 1), ("Phone", 1))
    assert reports["tickets-category"].rows == ((f"{category.parent.name} / {category.name}", 2),)
    assert reports["tickets-client"].rows == ((clinic.name, 1), ("No client organization", 1))
    assert reports["elapsed"].rows == (
        ("First response", 2, "12:30:00.0000005", "25:00:00.000001"),
        ("Resolution", 1, "25:00:00.000001", "25:00:00.000001"),
    )


def test_targets_due_vs_completed_pending_and_reopening(create, supervisor):
    ServiceTarget.objects.create(name="Service", first_response_minutes=60, resolution_minutes=60)
    now = START + 5 * HOUR
    met = move(create(START - HOUR), START)
    move(met, START + HOUR, Status.CLOSED)
    move(create(), START + HOUR + TICK)
    create(now - HOUR - TICK)  # unanswered and overdue
    create(now - HOUR)  # exactly due
    create(now)  # due later today
    reopened = move(create(), START + HOUR)
    reopened = move(reopened, START + 2 * HOUR, Status.OPEN)
    reports = tables(supervisor, now)
    assert reports["targets"].rows == (("First response", 2, 2, 2), ("Resolution", 1, 1, None))
    assert reports["client-service"].rows == (("No client organization", 5, 2, 2, 2, 1, 1, 0, 0),)
    assert [r[1] for r in reports["elapsed"].rows] == [3, 2]

    # Month rollover puts this one's response deadline in December. Its elapsed time
    # still belongs to November. After reopening, only the latest resolution counts.
    move(create(END - HOUR), END - TICK)
    move(reopened, END)
    reports = tables(supervisor)
    assert reports["targets"].rows == (("First response", 2, 4, 0), ("Resolution", 2, 1, None))
    assert reports["client-service"].rows == (("No client organization", 6, 2, 4, 0, 2, 1, 0, 0),)
    assert [r[1] for r in reports["elapsed"].rows] == [4, 3]


def test_service_includes_older_activity_without_counting_an_opening(create, supervisor):
    closed, due, resolved, quiet = [
        Client.objects.create(name=name) for name in ("Closed", "Due", "Resolved", "Quiet")
    ]
    complaint = move(create(START - 2 * HOUR, client=closed), START - HOUR)
    move(complaint, START, Status.CLOSED)
    move(create(START - HOUR, client=quiet), START)  # no resolution target
    ServiceTarget.objects.create(name="Service", first_response_minutes=60, resolution_minutes=120)
    create(START - HOUR, client=due)
    move(create(START - 2 * HOUR, client=resolved), START)
    both = move(create(END - 2 * HOUR), END - HOUR)
    move(both, END - TICK, Status.CLOSED)
    ServiceRequest.objects.filter(pk__in=[complaint.pk, both.pk]).update(is_complaint=True)
    with timezone.override("Asia/Tokyo"):
        reports = tables(supervisor)
    assert reports["client-service"].rows == (
        ("No client organization", 1, 1, 0, 0, 1, 0, 1, 1),
        ("Closed", 0, 0, 0, 0, 0, 0, 0, 1),
        ("Due", 0, 0, 1, 0, 0, 0, 0, 0),
        ("Resolved", 0, 0, 0, 0, 1, 0, 0, 0),
    )


def test_elapsed_without_targets_uses_first_qualifying_answer(create, supervisor):
    from desk.models import ContactDirection, ContactOutcome
    from desk.tests.test_my_work_filters import contact, lab_says, note

    ticket = create(first_entry_kind=EntryKind.REPLY)
    missed = create()
    with happened_at(START + HOUR):
        note(supervisor, ticket)
        contact(supervisor, missed, ContactDirection.TO_CLIENT, ContactOutcome.NO_ANSWER)
    with happened_at(START + 2 * HOUR):
        lab_says(supervisor, ticket)
    with happened_at(START + 3 * HOUR):
        contact(supervisor, missed, ContactDirection.TO_CLIENT)
        lab_says(supervisor, ticket)
    reopened = move(create(), START + 4 * HOUR)
    move(reopened, START + 5 * HOUR, Status.OPEN)
    create()
    reports = tables(supervisor)
    assert reports["elapsed"].rows == (
        ("First response", 3, "3:00:00", "4:00:00"),
        ("Resolution", 0, None, None),
    )


def work(ticket, user, minutes, *, day=MONTH, replaces=None):
    return TimeEntry.objects.create(
        ticket=ticket,
        person=replaces.person if replaces else user,
        actor=user,
        minutes=minutes,
        worked_on=day,
        work_note="Marker to exclude",
        reason="Amendment" if replaces else "",
        replaces=replaces,
    )


def test_minutes_follow_work_date_and_worker_through_corrections(
    create, agent, supervisor, clinic, category
):
    ticket = create(START - HOUR, client=clinic)
    outside = date(2026, 10, 31)
    original = work(ticket, agent, 4, day=outside)
    corrected = work(ticket, supervisor, 15, replaces=original)
    work(ticket, supervisor, 61, replaces=corrected)
    work(ticket, supervisor, 1, replaces=work(ticket, agent, 8), day=outside)
    work(ticket, supervisor, 0, replaces=work(ticket, supervisor, 7))
    work(ticket, supervisor, 12)
    reports = tables(supervisor)
    assert reports["tickets-team"].total == 0
    assert reports["work-person"].rows == ((agent.username, 61), (supervisor.username, 12))
    assert reports["work-team"].rows == (("Accessioning", 73),)
    assert reports["work-client"].rows == ((clinic.name, 73),)
    assert reports["work-category"].rows == ((f"{category.parent.name} / {category.name}", 73),)
    assert "Marker to exclude" not in str(reports)
    assert all(t.total == 73 for t in reports.values() if t.slug.startswith("work-"))


def test_complaints_can_close_in_another_month(create, supervisor):
    earlier = move(create(START - HOUR), START)
    both = move(create(), START + HOUR)
    now = create()
    move(earlier, START + HOUR, Status.CLOSED)
    move(both, START + 2 * HOUR, Status.CLOSED)
    ServiceRequest.objects.filter(pk__in=[earlier.pk, both.pk, now.pk]).update(is_complaint=True)
    create()
    assert tables(supervisor)["complaints"].rows == (("Opened", 2), ("Closed", 2))


def test_every_measure_excludes_restricted_tickets_even_in_mixed_groups(
    create, supervisor, make_user, agent, join, accessioning, privacy_category, clinic
):
    admin = make_user("administrator", "admin")
    join(agent, accessioning, lead=True)
    ServiceTarget.objects.create(name="Fast", first_response_minutes=60, resolution_minutes=60)
    public = move(create(client=clinic), START + HOUR)
    work(public, agent, 3)
    before = tables(admin)

    hidden = move(create(client=clinic, category=privacy_category), START + 5 * HOUR)
    move(hidden, START + 6 * HOUR, Status.CLOSED)
    ServiceRequest.objects.filter(pk=hidden.pk).update(is_complaint=True)
    work(hidden, agent, 97)
    for reader in (agent, supervisor, admin):
        assert tables(reader) == before
        reports = DeskReports(reader, now=END)
        for slug, table in before.items():
            exported = reports.export(reports.month(MONTH), slug)
            assert exported.headers == table.headers
            assert tuple(exported.rows) == table.rows


def test_ordinary_team_and_location_scope_applies_to_all_reports(
    create, agent, supervisor, join, quality, accessioning, clinic
):
    lead = join(agent, accessioning, lead=True)
    join(agent, quality)
    public = create(client=clinic)
    work(public, supervisor, 1)
    expected = tables(supervisor)
    other = create(team=quality, client=clinic)
    work(other, supervisor, 2)
    assert tables(agent) == expected  # even when ordinary scope covers both teams
    assert tables(supervisor)["work-team"].total == 3

    # Ticket location is stored independently of its team's current laboratory.
    region_lab = PerformingLaboratory.objects.create(name="Other", code="OTHER")
    ServiceRequest.objects.filter(pk=other.pk).update(laboratory=region_lab)
    RegionPolicy.objects.create(is_enabled=True)
    assert tables(supervisor)["work-team"].total == 0  # no grants or memberships
    join(supervisor, accessioning)
    assert tables(supervisor) == expected
    lead.delete()
    with pytest.raises(PermissionDenied):
        DeskReports(agent, now=END)


def test_human_staff_role_required(agent, clinic_portal, make_user, join, accessioning):
    inactive = make_user("inactive", "supervisor", is_active=False)
    system = make_user("robot", "supervisor")
    system.is_machine = True
    no_role = make_user("console", is_superuser=True)
    join(no_role, accessioning, lead=True)
    join(clinic_portal, accessioning, lead=True)
    for user in (agent, inactive, no_role, system, clinic_portal):
        with pytest.raises(PermissionDenied):
            DeskReports(user, now=END)


def test_fixed_queries_paginated_breakdowns_and_complete_export(
    supervisor, category, django_assert_num_queries
):
    teams = Team.objects.bulk_create(
        [Team(slug=f"team-{i}", name=f"Team {i:03}") for i in range(PAGE_SIZE + 1)]
    )
    clients = Client.objects.bulk_create(
        [Client(name="Example", account_number=f"C{i:03}") for i in range(PAGE_SIZE + 1)]
    )
    with happened_at(START):
        ServiceRequest.objects.bulk_create(
            ServiceRequest(
                category=category,
                channel=Channel.EMAIL,
                created_by=supervisor,
                subject="Synthetic",
                team=team,
                client=organization,
                laboratory_id=team.laboratory_id,
            )
            for team, organization in zip(teams, clients, strict=True)
        )
    reader = DeskReports(supervisor, now=END)
    period = reader.month(MONTH)
    # The original 14 queries, plus one aggregate for all resolution and rating counts.
    with django_assert_num_queries(15) as queries:
        reports = {table.slug: table for table in reader.tables(period)}
    assert sum("desk_ratinginvitation" not in row["sql"] for row in queries) == 14
    with django_assert_num_queries(1):
        assert reader.export(period, "service-ratings") == reports["service-ratings"]
    first = reports["tickets-team"]
    assert first.group_count == first.total == PAGE_SIZE + 1
    assert first.has_next and not first.has_previous and len(first.rows) == PAGE_SIZE
    second = {
        table.slug: table
        for table in reader.tables(period, pages={"tickets-team": 2, "client-service": 2})
    }
    last = second["tickets-team"]
    assert not last.has_next and last.has_previous and last.rows == ((teams[-1].name, 1),)
    assert reader.tables(period, pages={"tickets-team": 3})[0] == first
    with django_assert_num_queries(1):
        assert tuple(reader.export(period, "tickets-team").rows) == first.rows + last.rows
    service = reports["client-service"]
    assert service.has_next and service.group_count == PAGE_SIZE + 1
    expected = tuple((f"Example ({org.account_number})", 1, 0, 0, 0, 0, 0, 0, 0) for org in clients)
    assert service.rows == expected[:PAGE_SIZE]
    assert second["client-service"].rows == expected[PAGE_SIZE:]
    with django_assert_num_queries(1):
        assert tuple(reader.export(period, "client-service").rows) == expected


def test_repeated_names_distinguish_only_visible_groups(
    create, clinic, supervisor, agent, privacy_category
):
    for user in (agent, supervisor):
        user.first_name = "Taylor"
        user.last_name = "Example"
        user.save(update_fields=["first_name", "last_name"])
    other = Client.objects.create(name=clinic.name)
    work(create(client=clinic), agent, 7)
    work(create(client=other, category=privacy_category), supervisor, 4)
    reports = tables(supervisor)
    assert reports["client-service"].rows == ((clinic.name, 1, 0, 0, 0, 0, 0, 0, 0),)
    assert reports["work-client"].rows == ((clinic.name, 7),)
    assert reports["work-person"].rows == (("Taylor Example", 7),)
    work(create(client=other), supervisor, 3)
    reader = DeskReports(supervisor, now=END)
    period = reader.month(MONTH)
    reports = tables(supervisor)
    assert reports["work-client"].rows == (
        (f"{clinic.name} ({clinic.account_number})", 7),
        (f"{other.name} (organization #{other.pk})", 3),
    )
    assert reports["work-person"].rows == (
        ("Taylor Example (agent)", 7),
        ("Taylor Example (supervisor)", 3),
    )
    for slug in ("tickets-client", "work-client", "work-person"):
        assert tuple(reader.export(period, slug).rows) == reports[slug].rows


def test_old_ticket_first_answer_in_period_without_target(create, supervisor):
    from desk.tests.test_my_work_filters import lab_says

    older = create(START - 40 * HOUR)
    answered_before = create(START - 60 * HOUR)
    with happened_at(START - TICK):
        lab_says(supervisor, answered_before)
    with happened_at(START):
        lab_says(supervisor, older)
        lab_says(supervisor, answered_before)
    assert tables(supervisor)["elapsed"].rows[0] == ("First response", 1, "40:00:00", "40:00:00")
