"""Live management-review counts over arbitrary inclusive laboratory dates."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import User
from attachments.inspection import inspect_bytes
from core.models import LabModule
from core.modules import ModuleOff
from desk.models import ServiceRequest, Status
from desk.story import happened_at
from desk.tests.test_contract import new_request
from desk.tests.test_performance import move
from documents import services as document_services
from documents.sample import text_pdf
from documents.tests.conftest import grant
from documents.tests.test_reviews import at, in_effect
from documents.tests.test_reviews import review as sign_document_review
from internal_audits import services as audit_services
from internal_audits.models import ExternalAssessment
from internal_audits.tests.conftest import go, prepare_and_sign
from internal_audits.tests.test_services import start_audit
from management_reviews import services, summary
from nonconformance import proficiency, proficiency_signing
from nonconformance.indicator_models import Direction, Indicator, IndicatorReview, Measure
from nonconformance.models import Capa, CapaStatus
from nonconformance.tests.test_capa_summary import capa, nc, reopened, signed_closing
from nonconformance.tests.test_proficiency_domain import _sign
from region_access.models import RegionGrant, RegionPolicy
from service_levels.models import ServiceTarget
from taxonomy.models import RequestCategory
from teams.models import Team
from training import services as training_services
from training.models import TrainingType

pytestmark = pytest.mark.django_db

FIRST = date(2026, 10, 30)
LAST = date(2026, 11, 3)
START = datetime(2026, 10, 30, 4, tzinfo=UTC)
END = datetime(2026, 11, 4, 5, tzinfo=UTC)
NOW = datetime(2026, 11, 3, 17, tzinfo=UTC)
HOUR = timedelta(hours=1)
TICK = timedelta(microseconds=1)


@pytest.fixture(autouse=True)
def deployment(settings):
    settings.TIME_ZONE = "America/New_York"


@pytest.fixture
def review(module_on, lead):
    with happened_at(NOW):
        return services.create_review(
            actor=lead,
            title="Office handover review",
            held_on=LAST,
            starts_on=FIRST,
            ends_on=LAST,
            participants="Example review team",
            minutes="Reviewed the office handover.",
            decisions="Keep the current handover time.",
        )


def enable(key):
    return LabModule.objects.create(key=key, is_enabled=True, revision=1)


def figures(actor, review):
    return {
        section.title: {row.label: row.value for row in section.rows}
        for section in summary.counts(actor, review, now=NOW)
    }


def test_desk_figures_use_deployment_dates_and_exclude_restricted_categories(review, lead, admin):
    group = RequestCategory.objects.create(key="office-review", name="Office review")
    ordinary = RequestCategory.objects.create(key="office-hours", name="Office hours", parent=group)
    restricted = RequestCategory.objects.create(
        key="restricted-review", name="Restricted review", parent=group, is_restricted=True
    )
    ServiceTarget.objects.create(name="Example", first_response_minutes=60, resolution_minutes=60)

    def ticket(moment, category=ordinary):
        with happened_at(moment):
            return new_request(lead, category, channel="email", subject="Office hours")

    earlier = move(ticket(START - HOUR), START)
    earlier = move(earlier, START + TICK, Status.CLOSED)
    move(ticket(START), START + HOUR)
    late = move(ticket(START + HOUR), START + 3 * HOUR)
    ticket(NOW)
    ticket(START - HOUR - TICK)
    ticket(END)
    private = move(ticket(START, restricted), START + HOUR)
    private = move(private, START + HOUR + TICK, Status.CLOSED)
    ServiceRequest.objects.filter(pk__in=[earlier.pk, late.pk, private.pk]).update(
        is_complaint=True
    )

    # The saved dates determine the counts even if a stale caller passes different dates.
    review.starts_on = LAST
    expected = {
        "Tickets opened": 3,
        "Complaints opened": 1,
        "Complaints closed": 1,
        "First response targets met": 2,
        "First response targets missed": 1,
        "First response targets pending": 1,
        "Resolution targets met": 2,
        "Resolution targets missed": 1,
    }
    with timezone.override("Asia/Tokyo"):
        for actor in (lead, admin):
            assert figures(actor, review) == {"Tickets and service targets": expected}

    ServiceRequest.objects.filter(pk=late.pk).update(category=restricted)
    expected.update(
        {
            "Tickets opened": 2,
            "Complaints opened": 0,
            "First response targets missed": 0,
            "Resolution targets missed": 0,
        }
    )
    assert figures(admin, review) == {"Tickets and service targets": expected}


def test_counts_recheck_current_manager_access_and_management_switch(
    review, module_on, lead, admin, tech
):
    with pytest.raises(PermissionDenied):
        figures(tech, review)
    RegionPolicy.objects.create(is_enabled=True)
    with pytest.raises(PermissionDenied):
        figures(lead, review)
    grant = RegionGrant.objects.create(user=lead, granted_by=admin)
    assert set(figures(lead, review)) == {"Tickets and service targets"}
    User.objects.filter(pk=lead.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        figures(lead, review)
    lead.refresh_from_db()
    User.objects.filter(pk=lead.pk).update(is_active=True)
    assert set(figures(lead, review)) == {"Tickets and service targets"}
    RegionGrant.objects.filter(pk=grant.pk).update(revoked_at=NOW, revoked_by=admin)
    with pytest.raises(PermissionDenied):
        figures(lead, review)
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    with pytest.raises(ModuleOff):
        figures(admin, review)


def test_quality_counts_follow_signed_closings_latest_evaluations_and_period_end(
    review, lead, admin, tech
):
    module = enable("nonconformance")
    with happened_at(START):
        nc(lead, "Office records")
    signed = capa(lead, START)
    signed_closing(signed, admin, START + HOUR)
    reopened(signed)
    signed_closing(signed, admin, END - TICK)
    legacy = capa(lead, START - TICK)
    Capa.objects.filter(pk=legacy.pk).update(
        status=CapaStatus.CLOSED, closed_at=START, closed_by=admin, closure_note="Closed."
    )
    outside = capa(lead, END)
    signed_closing(outside, admin, END)

    with happened_at(START):
        event = proficiency.create_event(
            actor=lead,
            program="Example program",
            reference="EX-1",
            due_on=FIRST,
            analyst=tech,
            director=admin,
        )
        event = _sign(event, tech, proficiency_signing.sign_analyst)
        event = _sign(event, admin, proficiency_signing.sign_director)
        event = proficiency.evaluate(
            actor=lead,
            event=event,
            expected_revision=event.revision,
            score="A",
            acceptable=True,
            evaluation="Supplied result recorded.",
        )
    indicator = Indicator.objects.create(
        name="Office requests",
        definition="Count requests.",
        owner=lead,
        created_by=lead,
        starts_on=date(2026, 9, 1),
        review_months=1,
        measure=Measure.TICKETS,
        target=1,
        direction=Direction.MAXIMUM,
    )
    for month in (9, 10, 11):
        month_start = date(2026, month, 1)
        IndicatorReview.objects.create(
            indicator=indicator,
            period_start=month_start,
            period_end=month_start,
            action="Reviewed the requests.",
            recorded_by=lead,
        )
    result = figures(lead, review)
    assert result["Nonconformance and corrective action"] == {
        "Nonconformances raised": 1,
        "CAPAs opened": 1,
        "CAPA closings": 3,
    }
    assert result["Proficiency testing"] == {
        "Acceptable evaluations": 1,
        "Unacceptable evaluations": 0,
    }
    assert result["Quality indicators"] == {"Indicator reviews": 1}

    with happened_at(END):
        proficiency.evaluate(
            actor=lead,
            event=event,
            expected_revision=event.revision,
            score="A",
            acceptable=True,
            evaluation="Updated the supplied result summary.",
            reason="Corrected the recorded wording.",
        )
    assert figures(lead, review)["Proficiency testing"]["Acceptable evaluations"] == 0

    module.is_enabled = False
    module.save(update_fields=["is_enabled"])
    with CaptureQueriesContext(connection) as reads:
        assert set(figures(lead, review)) == {"Tickets and service targets"}
    assert all('"nonconformance_' not in query["sql"] for query in reads)


def test_audit_counts_use_signed_report_and_assessment_visit_dates(review, lead, admin):
    enable("internal_audits")
    team = Team.objects.create(name="Office records", slug="office-records")
    with happened_at(START):
        audit_services.save_settings(
            actor=lead, expected_revision=0, action_classes="Action", other_classes="Observation"
        )
        audit = audit_services.create_audit(
            actor=lead,
            title="Office records",
            areas="Handovers",
            processes="Daily handover",
            requirements="Office rules",
            criteria="Current procedure",
            planned_from=FIRST,
            planned_to=LAST,
            team=team,
            manager=admin,
            lead=lead,
            auditors=[],
        )
        audit = start_audit(audit, lead)
        go(
            audit_services.record_finding,
            lead,
            audit,
            statement="Two forms in use.",
            finding_class="Observation",
            requirement="Current procedure",
            evidence="Form list.",
            reason="Record the observation.",
        )
        prepare_and_sign(lead, audit, summary="Reviewed the office records.")
    for day in (FIRST - timedelta(days=1), LAST, LAST + timedelta(days=1)):
        ExternalAssessment.objects.create(
            body="Example visiting body",
            kind=ExternalAssessment.Kind.INSPECTION,
            visited_on=day,
            created_by=admin,
        )
    assert figures(lead, review)["Internal audits and external assessments"] == {
        "Internal audit reports signed": 1,
        "Findings in those reports": 1,
        "External assessment visits": 1,
    }


def test_training_and_document_counts_follow_latest_revision_and_signed_day(
    review, lead, admin, tech
):
    training = enable("training")
    enable("documents")
    fields = dict(
        kind=TrainingType.GENERAL,
        topic="Office handover",
        completed_on=FIRST,
        method="Workshop",
        trainer="Robin Example",
        attendees=[tech],
    )
    with happened_at(NOW):
        item = training_services.create_record(actor=lead, **fields)
        training_services.correct_record(
            actor=lead,
            record_id=item.record_id,
            expected_revision=item.revision,
            reason="Corrected the attendance date.",
            **{**fields, "completed_on": FIRST - timedelta(days=1)},
        )
        training_services.create_record(actor=lead, **{**fields, "completed_on": LAST})

    director = grant(admin, "approve_procedures")
    team = Team.objects.create(name="Handover", slug="handover")
    pdf = inspect_bytes("handover.pdf", text_pdf(["Office handover", "Synthetic test document."]))
    before = FIRST - timedelta(days=1)
    with at(before):
        document = document_services.create_document(
            actor=lead,
            number="OFFICE-001",
            title="Office handover",
            doc_type="procedure",
            owner_team=team,
        )
        version = in_effect(lead, director, document, pdf, day=before)
        sign_document_review(director, document, version)
    with at(LAST):
        sign_document_review(director, document, version)
    result = figures(lead, review)
    assert result["Training"] == {"Training records completed": 1}
    assert result["Controlled documents"] == {"Periodic document reviews signed": 1}

    training.is_enabled = False
    training.save(update_fields=["is_enabled"])
    result = figures(lead, review)
    assert set(result) == {"Tickets and service targets", "Controlled documents"}
