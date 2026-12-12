from datetime import date, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404

from accounts.models import User
from core.models import AuditEvent, LabModule
from training import selectors, services
from training.models import Attendance, Review, TrainingRecord, TrainingRevision, TrainingType

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


def test_session_and_personal_reading(lead, admin, tech, basic, version):
    record = services.create_record(actor=lead, **basic, version=version)
    latest = selectors.records(admin).get()
    assert latest == record
    assert latest.document_label == "DOC-101 · version 1"
    assert latest.document_id == version.document_id
    assert latest.revision == 1 and latest.next_on is None
    assert list(selectors.versions(lead)) == [version]
    rows = selectors.person_history(tech, tech.pk)
    assert [row.kind for row in rows] == ["Training", "Acknowledgement"]
    assert rows[0].record_id is None
    assert rows[0].status == "Awaiting review"
    assert rows[1].status == "Acknowledged"
    assert rows[0].document_id == rows[1].document_id == version.document_id
    assert selectors.person_history(lead, tech.pk)[0].record_id == record.record_id
    assert selectors.person_history(lead, lead.pk) == []
    assert list(selectors.people(tech)) == [tech]
    with pytest.raises(PermissionDenied):
        selectors.person_history(tech, admin.pk)


def review(actor, item, note="Checked against the original attendance sheet."):
    return services.review_record(
        actor=actor, record_id=item.record_id, expected_revision=item.revision, note=note
    )


def correct(actor, item, fields, reason="Corrected from the original attendance sheet."):
    return services.correct_record(
        actor=actor,
        record_id=item.record_id,
        expected_revision=item.revision,
        reason=reason,
        **fields,
    )


def test_review_and_correction_are_separate_attributed_entries(lead, admin, tech, basic):
    first = services.create_record(actor=lead, **basic)
    changed = {**basic, "attendees": [admin], "method": "One-to-one"}
    with pytest.raises(ValidationError, match="required"):
        correct(lead, first, changed, reason="  ")
    with pytest.raises(ValidationError, match="Change at least"):
        correct(lead, first, basic)
    with pytest.raises(ValidationError, match="required"):
        review(admin, first, note=" ")
    reviewed = review(admin, first)
    assert reviewed.revision == 2
    assert selectors.person_history(tech, tech.pk)[0].status == "Reviewed"
    with pytest.raises(ValidationError, match="changed"):
        correct(lead, first, changed)
    with pytest.raises(ValidationError, match="already"):
        review(admin, reviewed)
    new = correct(lead, reviewed, changed)
    with pytest.raises(ValidationError, match="changed"):
        review(lead, reviewed)
    assert new.revision == 3 and not hasattr(new, "review")
    assert selectors.person_history(tech, tech.pk) == []
    assert selectors.person_history(lead, admin.pk)[0].status == "Awaiting review"
    assert selectors.records(lead).get() == new
    newest, oldest = selectors.revisions(admin, first.record_id)
    assert newest.number == 2 and newest.recorded_by == lead
    assert newest.reason == "Corrected from the original attendance sheet."
    assert oldest.review.reviewer == admin
    assert oldest.attendees.get().person == tech
    assert oldest.method == "Workshop"
    with pytest.raises(PermissionDenied):
        review(admin, new)
    assert review(lead, new).revision == 4
    events = AuditEvent.objects.filter(
        object_type="training.trainingrecord", object_id=str(first.record_id)
    )
    assert list(events.values_list("action", flat=True)) == [
        "training.recorded",
        "training.reviewed",
        "training.corrected",
        "training.reviewed",
    ]
    assert events[0].actor == lead and events[1].actor == admin
    assert events[2].before == events[1].after
    assert events[2].reason == newest.reason
    assert events[2].after["review"] is None
    assert events[3].after["review"] == Review.objects.get(revision=new).pk


def test_attendee_cannot_review_even_as_admin_or_supervisor(lead, admin, tech, basic):
    item = services.create_record(actor=lead, **{**basic, "attendees": [tech, admin, lead]})
    for person in (admin, lead):
        with pytest.raises(PermissionDenied):
            review(person, item)
        with pytest.raises(DatabaseError), transaction.atomic():
            Review.objects.create(
                revision_id=item.pk, reviewer=person, reviewer_name="Reviewer", note="Read."
            )
    assert not Review.objects.exists()
    assert not AuditEvent.objects.filter(action="training.reviewed").exists()


def test_roster_preserves_names_and_retains_former_staff_on_correction(lead, tech, basic):
    tech.first_name, tech.last_name = "Lena", "Example"
    tech.save()
    fields = {
        **basic,
        "kind": TrainingType.BLOODBORNE,
        "summary": "Annual staff briefing",
        "trainer_qualifications": "Staff educator",
        "job_titles": {tech.pk: "Team lead"},
    }
    record = services.create_record(actor=lead, **fields)
    User.objects.filter(pk=tech.pk).update(first_name="Renamed", is_active=False)
    assert tech not in selectors.staff(lead)
    assert tech in selectors.staff(lead, revision=record)
    assert tech in selectors.people(lead)
    with pytest.raises(ValidationError, match="active staff"):
        services.create_record(actor=lead, **fields)
    with pytest.raises(PermissionDenied):
        selectors.person_history(tech, tech.pk)
    changed = correct(lead, record, {**fields, "summary": "Updated session summary"})
    person = changed.attendees.get()
    assert person.name == "Lena Example" and person.job_title == "Team lead"
    assert record.attendees.get().name == person.name
    assert len(selectors.person_history(lead, tech.pk)) == 1


@pytest.mark.parametrize("kind", [TrainingType.SECURITY, TrainingType.PRIVACY])
def test_awareness_types_require_summary(lead, basic, kind):
    fields = {**basic, "kind": kind}
    with pytest.raises(ValidationError) as caught:
        services.create_record(actor=lead, **fields)
    assert "summary" in caught.value.message_dict
    assert services.create_record(actor=lead, **fields, summary="Induction").kind == kind


def test_shipping_requires_its_details(lead, basic):
    fields = {
        **basic,
        "kind": TrainingType.SHIPPING,
        "materials": "Staff training register, item 12",
        "trainer_address": "1 Example Street",
        "certification": "The named attendees were trained and tested.",
    }
    for field in ("trainer_address", "materials", "certification"):
        with pytest.raises(ValidationError) as caught:
            services.create_record(actor=lead, **{**fields, field: " "})
        assert field in caught.value.message_dict
    item = services.create_record(actor=lead, **fields)
    assert item.certification == fields["certification"]


def test_invalid_fields_cannot_create_partial_records(lead, tech, basic, portal, make_user):
    today = basic["completed_on"]
    for invalid in (
        {"topic": " "},
        {"kind": "unknown"},
        {"method": "", "trainer": ""},
        {"trainer": "a" * 301},
        {"completed_on": today + timedelta(days=1)},
        {"expires_on": today},
        {"expires_on": today + timedelta(days=5), "repeat_months": 1},
        {"repeat_months": 0},
        {"repeat_months": True},
        {"repeat_months": 1.5},
        {"repeat_months": 1201},
        {"attendees": [tech, tech]},
        {"attendees": []},
        {"attendees": [portal]},
        {"attendees": [make_user("no_role")]},
        {
            "attendees": [
                User.objects.create_user(
                    "worker", "worker@example.invalid", is_machine=True, is_active=False
                )
            ]
        },
        {"job_titles": {lead.pk: "Not present"}},
        {"job_titles": {tech.pk: "Staff"}},
        {"certification": "Unrelated"},
        {
            "kind": TrainingType.BLOODBORNE,
            "summary": "Meeting",
            "trainer_qualifications": "Officer",
        },
        {"kind": TrainingType.BLOODBORNE, "summary": "Meeting", "job_titles": {tech.pk: "Agent"}},
    ):
        with pytest.raises(ValidationError):
            services.create_record(actor=lead, **{**basic, **invalid})
    assert not TrainingRecord.objects.exists()
    assert not AuditEvent.objects.filter(action__startswith="training.").exists()


def test_month_end_repeat_expiry_and_order(lead, basic, tech):
    first = services.create_record(
        actor=lead, **{**basic, "completed_on": date(2024, 1, 31), "repeat_months": 1}
    )
    assert first.next_on == date(2024, 2, 29)
    second = services.create_record(
        actor=lead, **{**basic, "completed_on": date(2024, 2, 15), "expires_on": date(2025, 1, 1)}
    )
    assert [item.next_on for item in selectors.person_history(tech, tech.pk)] == [
        second.expires_on,
        first.next_on,
    ]


def test_access_is_rechecked_on_every_read_and_write(lead, tech, portal, make_user, basic):
    item = services.create_record(actor=lead, **basic)
    for user in (tech, portal, make_user("root", is_superuser=True), lead):
        if user == lead:
            lead.groups.clear()
        for selector in (selectors.records, selectors.staff, selectors.versions):
            with pytest.raises(PermissionDenied):
                selector(user)
        with pytest.raises(PermissionDenied):
            selectors.revisions(user, item.record_id)
        with pytest.raises(PermissionDenied):
            services.create_record(actor=user, **basic)
        with pytest.raises(PermissionDenied):
            review(user, item)
        with pytest.raises(PermissionDenied):
            correct(user, item, {**basic, "topic": "New topic"})
        if user != tech:
            with pytest.raises(PermissionDenied):
                selectors.person_history(user, user.pk)
    assert TrainingRevision.objects.count() == 1


def test_switches_protect_reads_and_writes(lead, basic, tech, version, module_on):
    item = services.create_record(actor=lead, **basic, version=version)
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    assert not selectors.versions(lead).exists()
    entry = selectors.records(lead).get()
    assert entry.document_label == "Controlled document" and entry.document_id is None
    (personal,) = selectors.person_history(tech, tech.pk)
    assert personal.document_id is None and "DOC-101" not in personal.title
    with pytest.raises(Http404):
        services.create_record(actor=lead, **basic, version=version)
    with pytest.raises(Http404):
        review(lead, item)
    with pytest.raises(Http404):
        correct(lead, item, basic)
    independent = services.create_record(actor=lead, **basic)
    module_on.is_enabled = False
    module_on.save()
    with pytest.raises(Http404):
        selectors.records(lead)
    with pytest.raises(Http404):
        selectors.person_history(tech, tech.pk)
    with pytest.raises(Http404):
        review(lead, independent)
    with pytest.raises(Http404):
        services.create_record(actor=lead, **basic)


def test_historical_version_must_have_been_in_effect_at_training(
    lead, basic, tech, version, director, pdf
):
    from unittest.mock import patch

    from documents.tests.test_reading_requests import release

    today = basic["completed_on"]
    yesterday = today - timedelta(days=1)
    with pytest.raises(ValidationError, match="in effect"):
        services.create_record(
            actor=lead, **{**basic, "version": version, "completed_on": yesterday}
        )
    tomorrow = today + timedelta(days=1)
    second = release(lead, director, version.document, pdf, "2", today, effective=tomorrow)
    assert second not in selectors.versions(lead)
    with patch("training.selectors.laboratory_today", return_value=tomorrow):
        item = services.create_record(actor=lead, **{**basic, "version": version, "topic": ""})
        assert version in selectors.versions(lead)
        session, acknowledgement = selectors.person_history(tech, tech.pk)
        assert session.title == "Controlled document" and session.document_id is None
        assert acknowledgement.title.startswith("DOC-101 · version 1")
        assert selectors.records(lead).get().document_id == item.version.document_id
        with pytest.raises(ValidationError, match="in effect"):
            services.create_record(actor=lead, **basic, version=second)


def test_audit_failure_rolls_back_everything(lead, basic, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("Unavailable")

    item = services.create_record(actor=lead, **basic)
    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError):
        services.create_record(actor=lead, **basic)
    with pytest.raises(RuntimeError):
        review(lead, item)
    with pytest.raises(RuntimeError):
        correct(lead, item, {**basic, "topic": "Changed"})
    assert TrainingRecord.objects.count() == TrainingRevision.objects.count() == 1
    assert Attendance.objects.count() == 1 and not Review.objects.exists()
