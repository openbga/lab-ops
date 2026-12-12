from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.roles import REVIEW_CAPABILITY
from audit_review import reviews as activity
from audit_review.tests.test_reviews import sign
from core.models import Lab, LabCertificate, LabModule, SigningPolicy
from documents.tests import conftest as fixtures
from documents.tests.test_reading_requests import ack, assign, release
from documents.tests.test_reviews import at, in_effect, new_document, review, set_period
from due import people
from due.common import project
from due.sources import scope_for
from locations.models import PerformingLaboratory
from teams.models import TeamMembership
from training import services as training
from training.competence import services as competence
from training.models import TrainingType

admin = fixtures.admin
agent = fixtures.agent
director = fixtures.director
lead = fixtures.lead
make_user = fixtures.make_user
module_on = fixtures.module_on
pdf = fixtures.pdf
quick_password_hasher = fixtures.quick_password_hasher
team = fixtures.team
tech = fixtures.tech

pytestmark = pytest.mark.django_db
TODAY = date(2026, 3, 31)


def due(user, kind, *, day=TODAY, team=None, supervising=False, overdue=False):
    now = datetime.combine(day, time(12), tzinfo=timezone.get_default_timezone())
    scope = scope_for(user, now=now, team=team, supervising=supervising)
    source = next((source for source in people.sources(scope) if source.key == kind), None)
    if source is None:
        return []
    return [
        {**row, "url": source.url(row["identity"], row["destination"])}
        for row in project(source, scope, overdue=overdue).order_by("deadline", "identity")
    ]


def test_document_review_horizon_and_current_review(module_on, lead, director, tech, team, pdf):
    document = new_document(lead, team)
    version = in_effect(lead, director, document, pdf, day=date(2026, 1, 30))
    set_period(lead, document, 2)
    TeamMembership.objects.create(team=team, user=director, is_lead=True)
    key = "document-review"

    assert due(tech, key) == []
    assert due(lead, key) == []
    assert due(lead, key, team=team) == due(director, key, team=team) == due(director, key)
    before = due(director, key, overdue=True)
    assert [(row["number"], row["deadline"]) for row in before] == [
        (document.number, date(2026, 3, 30))
    ]
    assert before[0]["url"] == reverse("documents:detail", args=[document.pk]) + "#review-heading"

    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    assert due(director, key, day=TODAY) == []
    module_on.is_enabled = True
    module_on.save(update_fields=["is_enabled"])

    with at(TODAY):
        review(director, document, version)
    assert due(director, key) == []
    assert [row["deadline"] for row in due(director, key, day=date(2026, 5, 1))] == [
        date(2026, 5, 31)
    ]
    assert due(director, key, day=date(2026, 5, 31), overdue=True) == []

    with at(date(2026, 5, 31)):
        review(director, document, version, outcome="revision_needed", note="Update the steps.")
    assert due(director, key, day=date(2026, 6, 1)) == []


def test_document_review_respects_independence(module_on, lead, director, team, pdf):
    document = new_document(lead, team)
    in_effect(lead, director, document, pdf, day=date(2026, 1, 20))
    set_period(lead, document, 2)
    fixtures.grant(lead, "approve_procedures")
    key = "document-review"

    assert len(due(lead, key)) == 1
    SigningPolicy.objects.create(pk=1, independent_kinds=["document_review"])
    assert due(lead, key) == []
    assert len(due(lead, key, supervising=True)) == len(due(director, key)) == 1


def test_reading_stays_outstanding_until_signed_or_unassigned(
    module_on, lead, director, tech, agent, team, pdf
):
    document = new_document(lead, team)
    TeamMembership.objects.create(team=team, user=tech, is_lead=True)
    member = TeamMembership.objects.create(team=team, user=agent)
    asked = TODAY - timedelta(days=9)
    assign(lead, document, team=team)
    current = release(lead, director, document, pdf, "Current", asked)
    release(lead, director, document, pdf, "Future", TODAY, effective=TODAY + timedelta(days=1))
    key = "document-reading"

    own = due(tech, key)
    assert [(row["number"], row["deadline"], row["late"]) for row in own] == [
        (document.number, asked, False)
    ]
    assert own[0]["url"] == reverse("documents:detail", args=[document.pk])
    assert due(tech, key, overdue=True) == []
    assert due(tech, key, team=team) == own
    assert len(due(lead, key, team=team)) == 2
    assert len(due(lead, key, supervising=True)) == 2

    member.delete()
    assert due(agent, key) == []
    assert len(due(lead, key, team=team)) == 1
    with at(TODAY):
        ack(tech, document, current)
    assert due(tech, key) == []
    assert [row["deadline"] for row in due(tech, key, day=TODAY + timedelta(days=1))] == [
        TODAY + timedelta(days=1)
    ]


def test_training_uses_current_roster_and_renewal_date(lead, tech, agent, team):
    module = LabModule.objects.create(key="training", is_enabled=True, revision=1)
    TeamMembership.objects.create(team=team, user=tech, is_lead=True)
    TeamMembership.objects.create(team=team, user=agent)
    fields = {
        "kind": TrainingType.GENERAL,
        "topic": "Laboratory orientation",
        "completed_on": date(2025, 12, 31),
        "method": "Workshop",
        "trainer": "Example trainer",
        "attendees": [tech, agent],
    }
    with at(TODAY):
        course = training.create_record(actor=lead, repeat_months=2, **fields)
    key = "training-renewal"
    own = due(tech, key)
    assert [(row["identity"], row["deadline"], row["late"]) for row in own] == [
        (str(course.record_id), date(2026, 2, 28), True)
    ]
    assert own[0]["url"] == reverse("training:person", args=[tech.pk], query={"kind": "Training"})
    assert due(tech, key, team=team) == []
    assert due(lead, key) == []
    overseen = due(lead, key, team=team)
    assert len(overseen) == 1
    assert overseen[0]["url"] == reverse("training:detail", args=[course.record_id])
    assert due(lead, key, supervising=True) == overseen

    corrected_fields = {**fields, "attendees": [agent]}
    future = TODAY + timedelta(days=180)
    with at(TODAY):
        training.correct_record(
            actor=lead,
            record_id=course.record_id,
            expected_revision=course.revision,
            reason="Corrected the roster and expiry using the original attendance sheet.",
            expires_on=future,
            **corrected_fields,
        )
    assert due(tech, key) == []
    assert due(agent, key, overdue=True) == []
    assert [(row["identity"], row["deadline"]) for row in due(agent, key)] == [
        (str(course.record_id), future)
    ]

    module.is_enabled = False
    module.save(update_fields=["is_enabled"])
    assert due(agent, key) == []


def test_competency_tracks_current_result_and_current_staff_only(lead, tech, agent, team):
    module = LabModule.objects.create(key="training", is_enabled=True, revision=1)
    TeamMembership.objects.create(team=team, user=tech, is_lead=True)
    TeamMembership.objects.create(team=team, user=agent)
    day = date(2025, 12, 31)
    facts = {
        "assessed_on": day,
        "assessor": "Example evaluator",
        "assessor_role": "Supervisor",
        "outcome": "pass",
        "elements": [{"name": "Handoff", "assessed_on": day, "method": "Observation"}],
        "repeat_months": 2,
    }
    with at(TODAY):
        entry = competence.record_assessment(actor=lead, person=agent, area="Dispatch", **facts)
    key = "competency"
    own = due(agent, key)
    assert [(row["identity"], row["deadline"], row["late"]) for row in own] == [
        (str(entry.record_id), date(2026, 2, 28), True)
    ]
    assert own[0]["url"] == reverse("training:competence:assessment", args=[entry.record_id])
    assert due(tech, key, team=team) == []
    assert due(lead, key) == []
    assert due(lead, key, team=team) == due(lead, key, supervising=True) == own
    with at(TODAY):
        latest = competence.reassess(
            actor=lead,
            record_id=entry.record_id,
            expected_revision=entry.revision,
            **{**facts, "assessed_on": TODAY, "outcome": "further_work"},
        )
    assert due(agent, key, overdue=True) == []
    assert [row["deadline"] for row in due(agent, key)] == [date(2026, 5, 31)]
    agent.is_active = False
    agent.save(update_fields=["is_active"])
    assert due(lead, key, team=team) == due(lead, key, supervising=True) == []
    agent.is_active = True
    agent.save(update_fields=["is_active"])
    with at(TODAY):
        competence.void_assessment(
            actor=lead,
            record_id=entry.record_id,
            expected_revision=latest.revision,
            reason="Entered for the wrong person.",
        )
    assert due(agent, key) == []
    module.is_enabled = False
    module.save()
    assert due(lead, key, supervising=True) == []


def test_activity_review_uses_the_lab_day_and_current_interval(admin, tech, team, settings):
    settings.TIME_ZONE = "America/New_York"
    key = "activity-review"
    review_right = fixtures.grant(tech, REVIEW_CAPABILITY)
    assert due(review_right, key) == []
    activity.set_interval(
        actor=review_right, interval_days=30, expected_revision=0, reason="Review cycle."
    )
    assert due(review_right, key) == []
    with at(datetime(2026, 3, 1, 2, tzinfo=UTC)):
        signed = sign(review_right)
    native = activity.due_status(TODAY)
    assert native.due == date(2026, 3, 30)
    assert due(admin, key) == []
    assert [(row["number"], row["deadline"], row["url"]) for row in due(review_right, key)] == [
        (signed.number, native.due, reverse("audit_review:reviews"))
    ]
    with timezone.override(ZoneInfo("Asia/Tokyo")):
        assert due(review_right, key, overdue=True) == due(review_right, key)

    TeamMembership.objects.create(team=team, user=tech, is_lead=True)
    assert due(review_right, key, team=team) == []
    activity.set_interval(
        actor=review_right, interval_days=None, expected_revision=1, reason="Interval removed."
    )
    assert due(review_right, key) == []


def test_certificate_end_window_and_inclusive_last_day(admin, lead):
    Lab.objects.get_or_create(pk=1, defaults={"name": "Example laboratory"})
    LabCertificate.objects.create(authority="Example issuer", number="EX-NODATE")
    for number, days in (("EX-OLD", -1), ("EX-LAST", 0), ("EX-END", 90), ("EX-LATER", 91)):
        LabCertificate.objects.create(
            authority="Example issuer", number=number, valid_until=TODAY + timedelta(days=days)
        )
    key = "certificate-end"

    assert due(lead, key) == []
    assert [(row["number"], row["late"]) for row in due(admin, key)] == [
        ("EX-OLD", True),
        ("EX-LAST", False),
        ("EX-END", False),
    ]
    assert [row["number"] for row in due(admin, key, overdue=True)] == ["EX-OLD"]


def test_certificate_links_retain_both_laboratories_when_the_number_is_the_same(admin):
    Lab.objects.get_or_create(pk=1, defaults={"name": "Example laboratory"})
    other = PerformingLaboratory.objects.create(code="WEST", name="Western laboratory")
    records = [
        LabCertificate.objects.create(
            laboratory_id=owner, authority="Sample board", number="EX-123", valid_until=TODAY
        )
        for owner in (1, other.pk)
    ]
    assert {row["url"] for row in due(admin, "certificate-end")} == {
        reverse("lab-certificate-edit", args=[record.laboratory_id, record.pk])
        for record in records
    }


def test_credential_due_includes_only_the_owners_work_or_the_supervised_scope(
    admin, lead, tech, team
):
    Lab.objects.get_or_create(pk=1, defaults={"name": "Example laboratory"})
    other = PerformingLaboratory.objects.create(code="WEST", name="Western laboratory")
    licence = LabCertificate.objects.create(
        laboratory=other,
        kind=LabCertificate.Kind.LICENCE,
        owner=tech,
        authority="Example state",
        number="EX-L",
        valid_until=TODAY,
    )
    LabCertificate.objects.create(
        kind=LabCertificate.Kind.ACCREDITATION,
        authority="Example accreditor",
        number="EX-A",
        valid_until=TODAY - timedelta(days=1),
    )
    key = "certificate-end"
    TeamMembership.objects.create(team=team, user=tech)
    TeamMembership.objects.create(team=team, user=lead, is_lead=True)
    [own] = due(tech, key)
    assert own["number"] == "EX-L"
    assert own["url"] == reverse("lab-profile", args=[other.pk]) + f"#certificate-{licence.pk}"
    assert not due(lead, key)
    assert due(lead, key, team=team) == [own]
    assert [r["number"] for r in due(admin, key)] == ["EX-A", "EX-L"]
    assert [r["number"] for r in due(lead, key, supervising=True, overdue=True)] == ["EX-A"]
    licence.owner = None
    licence.save()
    assert not due(tech, key) and not due(lead, key, team=team)
