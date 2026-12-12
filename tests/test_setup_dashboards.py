from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.roles import REVIEW_CAPABILITY
from audit_review import reviews
from audit_review.models import Review
from core.models import Lab, LabCertificate
from desk import services
from desk.models import Channel, EntryKind, Status
from jobs.models import JobState, Notice, NoticeStatus
from jobs.registry import JOBS
from nonconformance.seed import happened_at
from service_levels.models import ServiceTarget
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.django_db


def dashboard(client, key):
    return client.get(reverse("dashboard"), {"dashboard": key})


def queues(response):
    assert response.status_code == 200
    return {row.row.key: row for row in response.context["queues"]}


def grant_review(user):
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename=REVIEW_CAPABILITY)
    )


def category(key, group=None, **fields):
    return RequestCategory.objects.create(key=key, name=key, parent=group, **fields)


def target(name, category=None, priority="", active=True):
    return ServiceTarget.objects.create(
        name=name,
        category=category,
        priority=priority,
        first_response_minutes=60,
        is_active=active,
    )


def ticket(admin, category, team, subject):
    return services.create_request(
        actor=admin,
        category=category,
        team=team,
        subject=subject,
        channel=Channel.PHONE,
        first_entry_kind=EntryKind.NOTE,
        first_entry_body="Example ticket note.",
    )


def test_setup_and_records_have_separate_audiences(client, staff):
    admin = staff("setup-admin", "admin")
    reviewer = staff("setup-reviewer", "technical")
    grant_review(reviewer)
    client.force_login(admin)
    assert dashboard(client, "laboratory-setup").status_code == 200
    assert dashboard(client, "records-review").status_code == 404
    client.force_login(reviewer)
    assert dashboard(client, "laboratory-setup").status_code == 404
    assert dashboard(client, "records-review").status_code == 200
    assert client.get(reverse("jobs:overview")).status_code == 403


def test_setup_uses_matching_target_at_default_priority(client, staff):
    admin = staff("target-admin", "admin")
    client.force_login(admin)
    group = category("Example group")
    group_covered = category("Covered by its group", group)
    covered_group = category("Covered group")
    category("Group target", covered_group)
    category("Any category urgent", group, default_priority=Priority.URGENT)
    missing = category("Uncovered", group)
    category("Inactive", group, is_active=False)
    dormant = category("Inactive group", is_active=False)
    category("Category in inactive group", dormant)
    target("Category at any priority", group_covered)
    target("Group at normal priority", covered_group, Priority.NORMAL)
    target("Global urgent", priority=Priority.URGENT)
    target("Uncovered urgent", missing, Priority.URGENT)
    target("Uncovered inactive", missing, Priority.NORMAL, active=False)

    row = queues(dashboard(client, "laboratory-setup"))["categories-without-target"]
    assert row.count == 1
    destination = client.get(row.url)
    assert destination.context["total"] == row.count
    assert destination.context["groups"][0].shown_children == [missing]
    target("Global any priority")
    assert queues(dashboard(client, "laboratory-setup"))["categories-without-target"].count == 0


def test_setup_counts_active_teams_and_open_work_using_the_same_scope(client, staff):
    admin = staff("routing-admin", "admin")
    technical = staff("routing-technical", "technical")
    inactive = staff("routing-inactive", "technical")
    inactive.is_active = False
    inactive.save(update_fields=["is_active"])
    unstaffed = Team.objects.create(name="Example empty team", slug="empty-example")
    staffed = Team.objects.create(name="Example staffed team", slug="staffed-example")
    TeamMembership.objects.create(team=unstaffed, user=inactive)
    TeamMembership.objects.create(team=staffed, user=technical)
    Team.objects.create(name="Example inactive team", slug="inactive-example", is_active=False)
    group = category("Example tickets")
    public = category("Open category", group)
    restricted = category("Restricted category", group, is_restricted=True)
    ticket(admin, public, unstaffed, "Example public subject")
    ticket(admin, restricted, unstaffed, "Example restricted subject")
    excluded = ticket(admin, public, unstaffed, "Example resolved subject")
    services.change_status(
        actor=admin,
        request=excluded,
        expected_revision=excluded.revision,
        status=Status.RESOLVED,
        summary="Example issue resolved.",
    )
    client.force_login(admin)
    row = queues(dashboard(client, "laboratory-setup"))["teams-without-active-members"]
    destination = client.get(row.url)
    assert unstaffed in destination.context["teams"]
    assert staffed not in destination.context["teams"]
    assert row.count == destination.context["total"]
    assert row.parts[0]["count"] == 2
    assert sum(team.open_count for team in destination.context["teams"]) == 2
    client.force_login(technical)
    team_counts = {t.pk: t.open_count for t in client.get(row.url).context["teams"]}
    assert team_counts[unstaffed.pk] == 1


def test_certificate_dates_are_inclusive_and_drill_down_to_the_same_counts(client, staff):
    admin = staff("certificate-admin", "admin")
    client.force_login(admin)
    Lab.objects.create(pk=1, name="Example lab")
    day = timezone.localdate(timezone=timezone.get_default_timezone())
    for expiry in (-1, 0, 90, 91, None):
        LabCertificate.objects.create(
            authority=f"Example issuer {expiry}",
            number=f"EXAMPLE-{expiry}",
            valid_until=None if expiry is None else day + timedelta(days=expiry),
        )
    response = dashboard(client, "laboratory-setup")
    row = queues(response)["certificates-ending"]
    assert row.count == 3
    assert row.url.endswith("#certificates-heading")
    assert client.get(row.url).context["total"] == 3
    for part, expected in zip(row.parts, (1, 2), strict=True):
        assert part["count"] == expected
        assert client.get(part["url"]).context["total"] == expected
    # The panel sorts by position and authority, and punctuation collates differently
    # between PostgreSQL locales. The status belongs to the actual end date.
    certificates = client.get(row.url).context["certificates"]
    assert {item.valid_until: item.state for item in certificates} == {
        day - timedelta(days=1): "expired",
        day: "current",
        day + timedelta(days=90): "current",
    }


def test_scheduler_uses_latest_start_and_same_attention_count(client, staff):
    admin = staff("jobs-admin", "admin")
    client.force_login(admin)
    start = timezone.now() - timedelta(hours=1)
    assert dashboard(client, "laboratory-setup").context["details"]["state"] == "never"
    JobState.objects.create(name=JOBS[0].name, last_started_at=start)
    for status, attempts in ((NoticeStatus.FAILED, 8), (NoticeStatus.WAITING, 1), ("waiting", 0)):
        Notice.objects.create(
            recipient=admin,
            topic="example",
            object_id=1,
            reference="EX-01",
            next_attempt_at=start,
            status=status,
            attempts=attempts,
        )
    reading = dashboard(client, "laboratory-setup").context["details"]
    assert reading == {"state": "stale", "latest": start, "attention": 2}
    assert client.get(reverse("jobs:overview")).context["counts"]["attention"] == 2


@override_settings(TIME_ZONE="America/New_York")
def test_records_matches_audit_review_due_and_missing_interval(client, staff):
    reviewer = staff("audit-reviewer", "technical")
    grant_review(reviewer)
    client.force_login(reviewer)
    assert dashboard(client, "records-review").context["details"]["audit"].state == "unset"
    today = timezone.localdate(timezone=timezone.get_default_timezone())
    reviews.set_interval(
        actor=reviewer, interval_days=7, expected_revision=0, reason="Example weekly review."
    )
    assert dashboard(client, "records-review").context["details"]["audit"].state == "none"
    with happened_at(timezone.now() - timedelta(days=9)):
        reviews.sign_review(
            actor=reviewer,
            period_from=today - timedelta(days=15),
            period_to=today - timedelta(days=10),
            examined=["changes"],
            outcome=Review.Outcome.NOTHING,
            findings="Example review found no issue.",
            follow_up="",
        )
    details = dashboard(client, "records-review").context["details"]["audit"]
    destination = client.get(reverse("audit_review:reviews")).context["state"]
    assert (details.due, details.state, details.days_left) == (
        destination.due,
        destination.state,
        destination.days_left,
    )
    assert details.state == "overdue"


def test_regional_admin_sees_only_scoped_open_work_and_notice_totals(client, regional_network):
    from jobs.models import JobOutcome
    from nonconformance import trends
    from region_access.models import RegionGrant, RegionPolicy
    from tests.test_dashboard import switch_on

    admin = regional_network.admin
    team = regional_network.teams["SOUTH"]
    kind = category("Example questions", category("Example topics"), default_team=team)
    switch_on("nonconformance")
    now = timezone.now()
    for country in ("CA", "AU"):
        item = services.create_request(
            actor=admin,
            category=kind,
            subject="Synthetic question",
            country=country,
            channel=Channel.PHONE,
            first_entry_kind=EntryKind.NOTE,
            first_entry_body="Example ticket note.",
        )
        Notice.objects.create(
            recipient=admin,
            topic="desk.request",
            object_id=item.pk,
            reference=item.number,
            next_attempt_at=now,
            status=NoticeStatus.FAILED,
        )
    _, (trend,) = trends.create_rule(
        actor=admin,
        name="Example trend",
        ticket_kind="ticket",
        categories=[kind.pk],
        grouping="category",
        period_days=7,
        threshold=2,
    )
    Notice.objects.create(
        recipient=admin,
        topic=trends.TOPIC,
        object_id=trend.pk,
        reference=trend.number,
        next_attempt_at=now,
        status=NoticeStatus.FAILED,
    )
    JobState.objects.create(
        name="count_trends",
        last_started_at=now,
        last_outcome=JobOutcome.SUCCEEDED,
        last_counts={"trends": 1},
    )
    RegionGrant.objects.create(
        user=admin, region=regional_network.regions["NORTH"], granted_by=admin
    )
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(admin)

    def check(expected_open, expected_attention):
        setup = dashboard(client, "laboratory-setup")
        row = queues(setup)["teams-without-active-members"]
        assert row.parts[0]["count"] == expected_open
        assert sum(t.open_count for t in client.get(row.url).context["teams"]) == expected_open
        assert setup.context["details"]["attention"] == expected_attention
        jobs = client.get(reverse("jobs:overview"))
        assert (
            jobs.context["counts"]["attention"]
            == len(jobs.context["notices"])
            == expected_attention
        )
        run = next(job for job in jobs.context["jobs"] if job["label"] == "Count trends")
        return run["did"], {n["reference"] for n in jobs.context["notices"]}

    summary, references = check(1, 1)
    assert summary == "Requires access to every region"
    assert item.number not in references and trend.number not in references
    RegionGrant.objects.create(user=admin, region=None, granted_by=admin)
    summary, references = check(2, 3)
    assert summary == "1 trend reached"
    assert item.number in references and trend.number in references
