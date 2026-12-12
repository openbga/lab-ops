"""Synthetic quality records across register, region and assignment boundaries."""

from datetime import UTC, date, datetime

import pytest
from django.contrib.auth.models import Group
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from checklists.models import ChecklistRun, ChecklistTemplate
from core.models import LabModule
from documents.changes import services as changes
from documents.models import Document
from internal_audits.models import ExternalAssessment, Programme
from labeval import register
from management_reviews.models import Review
from nonconformance.models import Nonconformance, Status
from region_access.models import RegionGrant, RegionPolicy
from retention.catalog import sources_for, target
from retention.services import change_hold, change_period
from retention.sources.quality import SOURCES
from retention.workspace import review
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.django_db
DAY = date(2024, 2, 29)


@pytest.fixture
def admin():
    user = User.objects.create_user("quality_admin", "quality@example.invalid")
    user.groups.add(Group.objects.get_or_create(name="admin")[0])
    LabModule.objects.bulk_create(
        LabModule(key=key, is_enabled=True, revision=1) for key in {s.module for s in SOURCES}
    )
    return user


def _hold(actor, key, record, *, release=False):
    return change_hold(
        actor=actor,
        source=key,
        record_id=str(record.pk),
        held=not release,
        expected_revision=int(release),
        reason="Review the office handover.",
    )


def test_current_closure_in_laboratory_zone_and_open_record_hold(admin, settings):
    settings.TIME_ZONE = "America/New_York"
    fields = dict(
        raised_by=admin,
        source="internal",
        severity="minor",
        title="Late callback",
        description="Private details",
    )
    closed = Nonconformance.objects.create(
        **fields,
        pk=45,
        number="NC-000045",
        status=Status.CLOSED,
        closed_at=datetime(2024, 3, 1, 2, tzinfo=UTC),
        closed_by=admin,
        owner=User.objects.create_user("owner"),
    )
    opened = Nonconformance.objects.create(**fields, pk=46, number="NC-000046")
    with timezone.override("Asia/Tokyo"):
        source, row = target(admin, "nonconformances", closed.pk)
        assert row.retained_on == DAY
        assert source.reference(row) == closed.number
        assert source.href(row) == reverse("nonconformance:detail", args=[closed.pk])
        assert {"title", "description", "source_request_id"} <= row.get_deferred_fields()
        assert source.records(admin).get(pk=opened.pk).retained_on is None
    assert _hold(admin, source.key, opened).held
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    assert source not in sources_for(admin, "quality")
    with pytest.raises(Http404):
        _hold(admin, source.key, opened, release=True)


def test_review_rechecks_region_access_even_after_placing_hold(admin, client):
    meeting = Review.objects.create(
        created_by=admin,
        title="Office handover",
        starts_on=DAY,
        ends_on=DAY,
        held_on=DAY,
        minutes="Review callbacks.",
        participants="Office manager",
        decisions="Amend the schedule.",
    )
    source, row = target(admin, "management-reviews", meeting.pk)
    assert row.retained_on == DAY
    assert source.reference(row) == meeting.number
    _hold(admin, source.key, meeting)
    client.force_login(admin)
    url = reverse("retention:review")
    filters = {"category": "quality", "mode": "held"}
    release = reverse("retention:release", args=[source.key, meeting.pk])
    response = client.get(url, filters)
    assert response.status_code == 200
    assert meeting.number in response.text and release in response.text
    assert meeting.title not in response.text
    pending = source.records(admin)
    RegionPolicy.objects.create(is_enabled=True)
    assert not pending.exists()
    assert client.get(release).status_code == 404
    assert client.get(url, filters | {"source": source.key}).status_code == 404
    response = client.get(url, filters)
    assert response.status_code == 200
    assert meeting.number not in response.text and release not in response.text
    assert not response.context["results"].page.paginator.count
    assert not review(admin, category="quality", mode="all", q=meeting.number).page
    restricted = {"management-reviews", "indicators", "checklist-templates"}
    assert restricted.isdisjoint({s.key for s in sources_for(admin, "quality")})
    with pytest.raises(Http404):
        target(admin, source.key, meeting.pk)
    with pytest.raises(Http404):
        _hold(admin, source.key, meeting, release=True)
    RegionGrant.objects.create(user=admin, granted_by=admin)
    assert restricted <= {s.key for s in sources_for(admin, "quality")}
    assert not _hold(admin, source.key, meeting, release=True).held


def test_checklist_assignment_only_while_team_active(admin):
    team = Team.objects.create(name="Office", slug="office")
    template = ChecklistTemplate.objects.create(
        title="Office handover",
        team=team,
        items=["Check callbacks"],
        frequency="daily",
        first_due_on=DAY,
        created_by=admin,
    )
    run = ChecklistRun.objects.create(template=template, due_on=DAY, created_by=admin)
    RegionPolicy.objects.create(is_enabled=True)
    with pytest.raises(Http404):
        target(admin, "checklist-runs", run.pk)
    TeamMembership.objects.create(user=admin, team=team)
    source, row = target(admin, "checklist-runs", run.pk)
    assert row.retained_on is None
    assert source.reference(row) == run.number
    assert _hold(admin, source.key, run).held
    team.is_active = False
    team.save()
    assert not source.records(admin).exists()
    with pytest.raises(Http404):
        _hold(admin, source.key, run, release=True)


def test_document_and_change_exclude_operator_text(admin):
    document = Document.objects.create(
        number="PRIVATE-TEXT",
        title="Private title",
        doc_type="policy",
        owner_team=Team.objects.create(name="Office", slug="office"),
        created_by=admin,
        retired_by=admin,
        retired_on=DAY,
        retirement_reason="Superseded.",
    )
    source, row = target(admin, "documents", document.pk)
    assert source.reference(row) == f"Document {document.pk}"
    assert {"number", "title"} <= row.get_deferred_fields()
    assert row.retained_on == DAY

    draft = changes.create(
        actor=admin,
        approver=admin,
        title="Private plan title",
        description="Office schedule",
        impact="Earlier callbacks",
        rationale="Avoid missed calls.",
        effective_on=DAY,
    )
    source, row = target(admin, "document-changes", draft.pk)
    assert row.retained_on is None
    assert not hasattr(row, "title")
    withdrawn = changes.withdraw(
        actor=admin, change=draft, expected_revision=1, reason="Plan superseded."
    )
    assert source.records(admin).get(pk=draft.pk).retained_on == timezone.localdate(
        withdrawn.withdrawn_at, timezone.get_default_timezone()
    )


def test_combined_quality_register_filters_dates_holds_and_numbers(admin):
    change_period(
        actor=admin,
        category="quality",
        amount=1,
        unit="months",
        expected_revision=0,
        reason="Monthly review.",
    )
    programme = Programme.objects.create(
        pk=77,
        number="PRG-000077",
        title="Service review",
        period_from=date(2024, 1, 1),
        period_to=DAY,
        approach="Review outstanding calls.",
        created_by=admin,
    )
    visit = ExternalAssessment.objects.create(
        pk=77,
        kind="inspection",
        body="Outside office",
        visited_on=DAY,
        created_by=admin,
    )
    draft = Nonconformance.objects.create(
        pk=77, number="NC-000077", raised_by=admin, source="internal", severity="minor"
    )

    due = review(admin, category="quality")
    assert {item.reference for item in due.page} == {programme.number, visit.number}
    assert all(item.due_on == date(2024, 3, 29) for item in due.page)
    _hold(admin, "external-assessments", visit)
    assert [item.reference for item in review(admin, category="quality").page] == [programme.number]
    held = review(admin, category="quality", mode="held")
    assert [item.reference for item in held.page] == [visit.number]
    for record in (draft, visit, programme):
        matched = review(admin, category="quality", mode="all", q=record.number)
        assert matched.page.paginator.count == 1
        assert [item.reference for item in matched.page] == [record.number]


def test_version_retirement_does_not_start_period_for_its_system(admin):
    system = register.register_system(
        actor=admin,
        owner=admin,
        name="Office rota",
        label="Candidate",
        supplier="Example office",
        intended_use="Allocate cover",
        configuration="Weekdays",
        risk_level=register.add_risk_level(actor=admin, name="Review", rank=10),
        risk_reason="Check for gaps.",
    )
    version = register.withdraw_version(
        actor=admin,
        pk=system.pk,
        revision=system.revision,
        version_pk=system.candidate.pk,
        reason="Waiting for approval.",
    )
    rows = review(admin, category="quality", mode="all").page
    assert {row.reference: row.retained_on for row in rows} == {
        f"System {system.pk}": None,
        f"Version {version.pk}": version.retired_on,
    }
    href = reverse("labeval:system-detail", args=[system.pk])
    assert {row.href for row in rows} == {href, f"{href}#version-{version.pk}"}
