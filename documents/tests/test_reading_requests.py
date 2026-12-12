"""Reading of controlled documents through the services: assigning a document for reading, who is
asked and from when, the rule for a version that needs no new reading, removing an assignment,
acknowledging with a sign-off, where each request stands on a day, and the database guards of
migration 0004. Synthetic data only."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.http import Http404

from accounts.models import User
from core import signoffs
from core.models import AuditEvent, LabModule, SignOff, SignOffMeaning
from core.modules import ModuleOff
from documents import reading, services
from documents.models import ReadingAssignment, ReadingRequest, Version
from teams.models import Team, TeamMembership
from teams.services import add_member

from .test_reviews import at, fresh

# ------------------------------------------------------------------------------ helpers


def events(document, action):
    return list(
        AuditEvent.objects.filter(
            object_type="documents.document", object_id=str(document.pk), action=action
        ).order_by("pk")
    )


def release(lead, director, document, pdf, label, day, effective=None, needs_reading=True):
    """A version uploaded, approved and given its effective date on `day` (the laboratory's
    calendar), taking effect from `effective` (default `day`)."""
    with at(day):
        current = fresh(document)
        version = services.add_version(
            actor=lead,
            document=current,
            label=label,
            change_summary="Change.",
            upload=pdf,
            expected_revision=current.revision,
            needs_reading=needs_reading,
        )
        current = fresh(document)
        services.submit_version(
            actor=lead,
            document=current,
            version_id=version.pk,
            expected_revision=current.revision,
            reason="The draft is ready for approval.",
        )
        current = fresh(document)
        services.approve_version(
            actor=director,
            document=current,
            version_id=version.pk,
            expected_revision=current.revision,
            reason="Checked the draft and its file.",
        )
        current = fresh(document)
        services.schedule_version(
            actor=lead,
            document=current,
            version_id=version.pk,
            effective_from=effective or day,
            expected_revision=current.revision,
            reason="Release the approved document for use.",
        )
    return fresh(version)


def assign(actor, document, *, team=None, person=None, revision=None):
    current = fresh(document)
    return reading.assign(
        actor=actor,
        document=current,
        expected_revision=current.revision if revision is None else revision,
        team=team,
        person=person,
        reason="The assignee uses this document in their work.",
    )


def remove(actor, document, assignment, reason="No longer needs it."):
    current = fresh(document)
    return reading.remove_assignment(
        actor=actor,
        document=current,
        assignment_id=assignment.pk,
        reason=reason,
        expected_revision=current.revision,
    )


def ack(user, document, version, *, reason="Read before applying the procedure.", **kwargs):
    user = User.objects.get(pk=user.pk)
    kwargs.setdefault("password_hash", user.password)
    return reading.acknowledge(
        actor=user, document=fresh(document), version_id=version.pk, reason=reason, **kwargs
    )


def asked_people(version):
    return set(ReadingRequest.objects.filter(version=version).values_list("person_id", flat=True))


def request_of(person, version):
    return ReadingRequest.objects.get(person=person, version=version)


def status_of(person, version, day):
    found = {r.person_id: r.status for r in reading.version_requests(fresh(version), day)}
    return found[person.pk]


@pytest.fixture
def today(module_on):
    return services.laboratory_today()


@pytest.fixture
def document(module_on, lead, team):
    return services.create_document(
        actor=lead,
        number="SOP-CHEM-012",
        title="Glucose assay",
        doc_type="procedure",
        owner_team=team,
    )


@pytest.fixture
def start(today):
    """The day the first version took effect, in the past."""
    return today - timedelta(days=30)


@pytest.fixture
def v1(lead, director, document, pdf, start):
    return release(lead, director, document, pdf, "1", start)


@pytest.fixture
def reader(make_user):
    return make_user("reader", "technical", first_name="Test", last_name="Reader")


@pytest.fixture
def other_reader(make_user):
    return make_user("reader2", "client_services", first_name="Other", last_name="Reader")


@pytest.fixture
def third_reader(make_user):
    return make_user("reader3", "supervisor", first_name="Third", last_name="Reader")


# ------------------------------------------------------------------------------ assigning


@pytest.mark.django_db
def test_assigning_a_team_asks_its_members_and_records_both_events(
    lead, document, v1, team, reader, other_reader, today
):
    for member in (reader, other_reader):
        TeamMembership.objects.create(team=team, user=member)
    revision = fresh(document).revision
    assignment, asked = assign(lead, document, team=team)
    assert fresh(document).revision == revision + 1
    assert assignment.team_id == team.pk and assignment.person_id is None
    assert asked == {v1.pk: sorted([reader.pk, other_reader.pk])}
    assert asked_people(v1) == {reader.pk, other_reader.pk}
    assert all(r.asked_on == today for r in ReadingRequest.objects.filter(version=v1))
    (assigned,) = events(document, "document.reading_assigned")
    assert assigned.actor_id == lead.pk
    assert assigned.after == {
        "assignment": assignment.pk,
        "person": None,
        "team": team.pk,
        "name": "Chemistry",
    }
    (asked_event,) = events(document, "document.reading_asked")
    assert asked_event.after == {
        "version": v1.pk,
        "people": sorted([reader.pk, other_reader.pk]),
        "asked_on": today.isoformat(),
        "because": "assigned",
        "assignment": assignment.pk,
    }


@pytest.mark.django_db
def test_assigning_a_person_asks_them_and_names_them_in_the_event(
    lead, document, v1, reader, today
):
    revision = fresh(document).revision
    assignment, asked = assign(lead, document, person=reader)
    assert fresh(document).revision == revision + 1
    assert asked == {v1.pk: [reader.pk]}
    (assigned,) = events(document, "document.reading_assigned")
    assert assigned.after["person"] == reader.pk and assigned.after["team"] is None
    assert assigned.after["name"] == "Test Reader"
    (asked_event,) = events(document, "document.reading_asked")
    assert asked_event.after["people"] == [reader.pk]
    assert asked_event.after["because"] == "assigned"
    assert request_of(reader, v1).asked_on == today


@pytest.mark.django_db
def test_assignment_asks_for_the_version_in_effect_and_the_scheduled_one(
    lead, director, document, pdf, v1, reader, today
):
    v2 = release(lead, director, document, pdf, "2", today, effective=today + timedelta(days=3))
    _, asked = assign(lead, document, person=reader)
    assert set(asked) == {v1.pk, v2.pk}
    assert request_of(reader, v1).asked_on == today
    assert request_of(reader, v2).asked_on == today + timedelta(days=3)
    # The scheduled version's request is on the To read list only from its day.
    assert [r.version_id for r in reading.to_read(reader, today)] == [v1.pk]
    assert [r.version_id for r in reading.to_read(reader, today + timedelta(days=3))] == [v2.pk]


@pytest.mark.django_db
def test_assigning_a_document_with_no_version_in_effect_asks_nobody(lead, document, reader):
    assignment, asked = assign(lead, document, person=reader)
    assert asked == {} and ReadingRequest.objects.count() == 0
    assert events(document, "document.reading_asked") == []
    assert assignment.pk is not None


@pytest.mark.django_db
@pytest.mark.parametrize("target", ["both", "neither"])
def test_exactly_one_target_is_needed(lead, document, team, reader, target):
    kwargs = {"team": team, "person": reader} if target == "both" else {}
    with pytest.raises(ValidationError) as caught:
        assign(lead, document, **kwargs)
    expected = reading.ASSIGN_ONE if target == "both" else reading.ASSIGN_NONE
    assert expected in caught.value.messages
    assert ReadingAssignment.objects.count() == 0


@pytest.mark.django_db
def test_an_inactive_team_is_refused(lead, document, team):
    Team.objects.filter(pk=team.pk).update(is_active=False)
    with pytest.raises(ValidationError) as caught:
        assign(lead, document, team=team)
    assert "team" in caught.value.error_dict


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["portal", "no_role"])
def test_a_portal_account_or_staff_without_a_role_is_not_assigned(request, lead, document, who):
    person = request.getfixturevalue(who)
    with pytest.raises(ValidationError) as caught:
        assign(lead, document, person=person)
    assert "person" in caught.value.error_dict
    assert ReadingAssignment.objects.count() == 0


@pytest.mark.django_db
def test_an_inactive_person_is_refused(lead, document, reader):
    User.objects.filter(pk=reader.pk).update(is_active=False)
    with pytest.raises(ValidationError) as caught:
        assign(lead, document, person=reader)
    assert "person" in caught.value.error_dict


@pytest.mark.django_db
def test_the_same_team_or_person_is_not_assigned_twice(lead, document, team, reader):
    assign(lead, document, team=team)
    assign(lead, document, person=reader)
    with pytest.raises(ValidationError) as caught:
        assign(lead, document, team=team)
    assert reading.ASSIGNED_TEAM in caught.value.messages
    with pytest.raises(ValidationError) as caught:
        assign(lead, document, person=reader)
    assert reading.ASSIGNED_PERSON in caught.value.messages
    assert ReadingAssignment.objects.count() == 2


@pytest.mark.django_db
def test_a_removed_assignment_can_be_made_again(lead, document, reader):
    first, _ = assign(lead, document, person=reader)
    remove(lead, document, first)
    second, _ = assign(lead, document, person=reader)
    assert second.pk != first.pk and ReadingAssignment.objects.count() == 2


@pytest.mark.django_db
@pytest.mark.parametrize("retired_in", [0, 5])
def test_a_retired_or_retiring_document_is_not_assigned(lead, document, reader, today, retired_in):
    current = fresh(document)
    services.retire_document(
        actor=lead,
        document=current,
        retired_on=today + timedelta(days=retired_in),
        reason="Superseded.",
        expected_revision=current.revision,
    )
    with pytest.raises(ValidationError) as caught:
        assign(lead, document, person=reader)
    assert reading.ASSIGN_RETIRED in caught.value.messages


@pytest.mark.django_db
def test_a_stale_revision_is_refused(lead, document, reader):
    stale = fresh(document).revision - 1
    with pytest.raises(ValidationError) as caught:
        assign(lead, document, person=reader, revision=stale)
    assert services.STALE in caught.value.messages
    assert ReadingAssignment.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["tech", "agent", "director"])
def test_only_a_supervisor_assigns(request, document, reader, who):
    with pytest.raises(PermissionDenied):
        assign(request.getfixturevalue(who), document, person=reader)
    assert ReadingAssignment.objects.count() == 0


@pytest.mark.django_db
def test_an_admin_assigns_as_a_supervisor_does(admin, document, reader):
    assignment, _ = assign(admin, document, person=reader)
    assert assignment.added_by_id == admin.pk


@pytest.mark.django_db
def test_nothing_is_assigned_while_the_module_is_off(lead, document, reader):
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    with pytest.raises(ModuleOff):
        assign(lead, document, person=reader)
    with pytest.raises(ModuleOff):
        ack(reader, document, Version(pk=1))
    assert ReadingAssignment.objects.count() == 0


# ------------------------------------------------------------------------------ who is asked


@pytest.mark.django_db
def test_scheduling_asks_everyone_assigned_from_the_effective_date(
    lead, director, document, pdf, team, reader, other_reader, third_reader, today
):
    TeamMembership.objects.create(team=team, user=reader)
    assign(lead, document, team=team)
    assign(lead, document, person=other_reader)
    assign(lead, document, person=reader)  # a member and named: asked once
    day = today + timedelta(days=2)
    v1 = release(lead, director, document, pdf, "1", today, effective=day)
    assert asked_people(v1) == {reader.pk, other_reader.pk}
    assert third_reader.pk not in asked_people(v1)
    assert {r.asked_on for r in ReadingRequest.objects.filter(version=v1)} == {day}
    (asked_event,) = events(document, "document.reading_asked")
    assert asked_event.after == {
        "version": v1.pk,
        "people": sorted([reader.pk, other_reader.pk]),
        "asked_on": day.isoformat(),
        "because": "effective",
    }


@pytest.mark.django_db
def test_scheduling_for_today_asks_from_today(lead, director, document, pdf, reader, today):
    assign(lead, document, person=reader)
    v1 = release(lead, director, document, pdf, "1", today)
    assert request_of(reader, v1).asked_on == today
    assert [r.version_id for r in reading.to_read(reader, today)] == [v1.pk]


@pytest.mark.django_db
def test_a_new_version_asks_the_people_assigned_again(
    lead, director, document, pdf, v1, reader, today
):
    assign(lead, document, person=reader)
    v2 = release(lead, director, document, pdf, "2", today, effective=today + timedelta(days=1))
    assert asked_people(v2) == {reader.pk}
    assert request_of(reader, v2).asked_on == today + timedelta(days=1)


@pytest.mark.django_db
def test_nothing_is_asked_when_nobody_is_assigned(lead, director, document, pdf, today):
    release(lead, director, document, pdf, "1", today)
    assert ReadingRequest.objects.count() == 0


@pytest.mark.django_db
def test_a_member_added_to_an_assigned_team_is_asked_for_both_versions(
    lead, director, document, pdf, v1, team, reader, other_reader, today
):
    TeamMembership.objects.create(team=team, user=reader)
    assign(lead, document, team=team)
    v2 = release(lead, director, document, pdf, "2", today, effective=today + timedelta(days=4))
    add_member(actor=lead, team=team, user=other_reader)
    assert request_of(other_reader, v1).asked_on == today
    assert request_of(other_reader, v2).asked_on == today + timedelta(days=4)
    asked = [e for e in events(document, "document.reading_asked") if e.after.get("team")]
    assert {e.after["version"] for e in asked} == {v1.pk, v2.pk}
    assert all(e.after["because"] == "team" and e.after["team"] == team.pk for e in asked)
    assert all(e.after["people"] == [other_reader.pk] for e in asked)


@pytest.mark.django_db
def test_a_member_of_an_unassigned_team_is_not_asked(
    lead, document, v1, team, reader, other_reader
):
    elsewhere = Team.objects.create(slug="hematology", name="Hematology")
    assign(lead, document, team=team)
    add_member(actor=lead, team=elsewhere, user=reader)
    assert asked_people(v1) == set()
    assert events(document, "document.reading_asked") == []


@pytest.mark.django_db
def test_a_member_is_not_asked_for_a_removed_assignment_or_a_retired_document(
    lead, document, v1, team, reader, other_reader, today
):
    first, _ = assign(lead, document, team=team)
    remove(lead, document, first)
    add_member(actor=lead, team=team, user=reader)
    assert asked_people(v1) == set()
    assign(lead, document, team=team)
    assert asked_people(v1) == {reader.pk}
    current = fresh(document)
    services.retire_document(
        actor=lead,
        document=current,
        retired_on=today + timedelta(days=1),
        reason="Superseded.",
        expected_revision=current.revision,
    )
    add_member(actor=lead, team=team, user=other_reader)
    assert asked_people(v1) == {reader.pk}


@pytest.mark.django_db
def test_a_member_added_twice_over_is_asked_once(lead, document, v1, team, reader):
    assign(lead, document, person=reader)
    add_member(actor=lead, team=team, user=reader)
    assign(lead, document, team=team)
    assert ReadingRequest.objects.filter(person=reader, version=v1).count() == 1


@pytest.mark.django_db
def test_a_portal_account_is_never_asked(lead, document, v1, team, portal, reader):
    TeamMembership.objects.create(team=team, user=portal)
    TeamMembership.objects.create(team=team, user=reader)
    assign(lead, document, team=team)
    assert asked_people(v1) == {reader.pk}
    assert reading.assigned_people(document) == {reader.pk}


# ------------------------------------------------------------------------------ no new reading


@pytest.mark.django_db
def test_a_version_needing_no_new_reading_asks_only_those_who_have_not_read_the_last(
    lead, director, document, pdf, reader, other_reader, start
):
    v1 = release(lead, director, document, pdf, "1", start)
    with at(start + timedelta(days=1)):
        assign(lead, document, person=reader)
        assign(lead, document, person=other_reader)
    with at(start + timedelta(days=2)):
        ack(reader, document, v1)
    v2 = release(lead, director, document, pdf, "2", start + timedelta(days=3), needs_reading=False)
    assert asked_people(v2) == {other_reader.pk}
    # Walking back: v3 needs no reading either, and the person who read v1 has read what v2
    # replaced.
    v3 = release(lead, director, document, pdf, "3", start + timedelta(days=5), needs_reading=False)
    assert asked_people(v3) == {other_reader.pk}


@pytest.mark.django_db
def test_reading_a_no_reading_version_excuses_the_next_one_too(
    lead, director, document, pdf, reader, other_reader, start
):
    v1 = release(lead, director, document, pdf, "1", start)
    with at(start + timedelta(days=1)):
        assign(lead, document, person=reader)
        assign(lead, document, person=other_reader)
        ack(reader, document, v1)
    v2 = release(lead, director, document, pdf, "2", start + timedelta(days=3), needs_reading=False)
    with at(start + timedelta(days=4)):
        ack(other_reader, document, v2)
    v3 = release(lead, director, document, pdf, "3", start + timedelta(days=5), needs_reading=False)
    assert asked_people(v3) == set()
    asked_versions = {e.after["version"] for e in events(document, "document.reading_asked")}
    assert asked_versions == {v1.pk, v2.pk}  # nothing was asked of v3


@pytest.mark.django_db
def test_a_version_needing_reading_asks_everyone_even_those_who_read_the_last(
    lead, director, document, pdf, reader, start
):
    v1 = release(lead, director, document, pdf, "1", start)
    with at(start + timedelta(days=1)):
        assign(lead, document, person=reader)
        ack(reader, document, v1)
    v2 = release(lead, director, document, pdf, "2", start + timedelta(days=3))
    assert asked_people(v2) == {reader.pk}


@pytest.mark.django_db
def test_a_newcomer_is_asked_to_read_a_no_reading_version_in_effect(
    lead, director, document, pdf, reader, other_reader, start
):
    release(lead, director, document, pdf, "1", start)
    with at(start + timedelta(days=1)):
        assign(lead, document, person=reader)
    v2 = release(lead, director, document, pdf, "2", start + timedelta(days=3), needs_reading=False)
    assert asked_people(v2) == {reader.pk}  # nobody had read v1: they are asked
    with at(start + timedelta(days=6)):
        assign(lead, document, person=other_reader)
    assert request_of(other_reader, v2).asked_on == start + timedelta(days=6)


@pytest.mark.django_db
def test_a_version_without_a_recorded_answer_asks_like_one_needing_reading(
    lead, director, document, pdf, reader, start
):
    v1 = release(lead, director, document, pdf, "1", start)
    with at(start + timedelta(days=1)):
        assign(lead, document, person=reader)
        ack(reader, document, v1)
    # An older version: approved, then its answer not recorded (the guard is lifted for this
    # transaction only).
    day = start + timedelta(days=3)
    with at(day):
        current = fresh(document)
        v2 = services.add_version(
            actor=lead,
            document=current,
            label="2",
            change_summary="Change.",
            upload=pdf,
            expected_revision=current.revision,
            needs_reading=False,
        )
        for step in (services.submit_version, services.approve_version):
            current = fresh(document)
            actor = lead if step is services.submit_version else director
            step(
                actor=actor,
                document=current,
                version_id=v2.pk,
                reason="Prepared this version for release.",
                expected_revision=current.revision,
            )
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute("ALTER TABLE documents_version DISABLE TRIGGER document_version_reading")
            cursor.execute(
                "UPDATE documents_version SET needs_reading = NULL WHERE id = %s", [v2.pk]
            )
        current = fresh(document)
        services.schedule_version(
            actor=lead,
            document=current,
            version_id=v2.pk,
            effective_from=day,
            expected_revision=current.revision,
            reason="Release the approved document for use.",
        )
    assert fresh(v2).needs_reading is None
    assert asked_people(v2) == {reader.pk}


# ------------------------------------------------------------------------------ removing


@pytest.mark.django_db
def test_removing_an_assignment_keeps_the_requests_and_leaves_the_to_read_list(
    lead, document, v1, reader, today
):
    assignment, _ = assign(lead, document, person=reader)
    assert [r.version_id for r in reading.to_read(reader, today)] == [v1.pk]
    removed = remove(lead, document, assignment, reason="Moved to another site.")
    assert removed.removed_at is not None and removed.removed_by_id == lead.pk
    assert removed.removal_reason == "Moved to another site."
    assert ReadingRequest.objects.filter(person=reader, version=v1).count() == 1
    assert list(reading.to_read(reader, today)) == []
    assert status_of(reader, v1, today) == reading.NO_LONGER
    (event,) = events(document, "document.reading_unassigned")
    assert event.reason == "Moved to another site."
    assert event.before["person"] == reader.pk and event.before["name"] == "Test Reader"
    assert reading.assigned_people(document) == set()


@pytest.mark.django_db
def test_removal_advances_the_revision(lead, document, reader):
    assignment, _ = assign(lead, document, person=reader)
    revision = fresh(document).revision
    remove(lead, document, assignment)
    assert fresh(document).revision == revision + 1


@pytest.mark.django_db
def test_another_assignment_still_covering_the_person_keeps_them_listed(
    lead, document, v1, team, reader, today
):
    TeamMembership.objects.create(team=team, user=reader)
    by_team, _ = assign(lead, document, team=team)
    by_name, _ = assign(lead, document, person=reader)
    remove(lead, document, by_team)
    assert [r.version_id for r in reading.to_read(reader, today)] == [v1.pk]
    assert status_of(reader, v1, today) == reading.WAITING
    remove(lead, document, by_name)
    assert list(reading.to_read(reader, today)) == []


@pytest.mark.django_db
def test_removing_twice_is_refused(lead, document, reader):
    assignment, _ = assign(lead, document, person=reader)
    remove(lead, document, assignment)
    with pytest.raises(ValidationError) as caught:
        remove(lead, document, assignment)
    assert reading.ALREADY_REMOVED in caught.value.messages


@pytest.mark.django_db
@pytest.mark.parametrize("reason", ["", "   ", None])
def test_a_removal_needs_a_reason(lead, document, reader, reason):
    assignment, _ = assign(lead, document, person=reader)
    with pytest.raises(ValidationError) as caught:
        remove(lead, document, assignment, reason=reason)
    assert "reason" in caught.value.error_dict
    assert fresh(assignment).removed_at is None


@pytest.mark.django_db
def test_an_assignment_of_another_document_is_not_found(lead, document, team, reader):
    other = services.create_document(
        actor=lead, number="SOP-OTHER-1", title="Other", doc_type="procedure", owner_team=team
    )
    assignment, _ = assign(lead, other, person=reader)
    with pytest.raises(Http404):
        remove(lead, document, assignment)
    with pytest.raises(Http404):
        reading.remove_assignment(
            actor=lead,
            document=fresh(document),
            assignment_id=None,
            reason="x",
            expected_revision=fresh(document).revision,
        )


@pytest.mark.django_db
def test_only_a_supervisor_removes_and_a_stale_revision_is_refused(lead, tech, document, reader):
    assignment, _ = assign(lead, document, person=reader)
    with pytest.raises(PermissionDenied):
        remove(tech, document, assignment)
    with pytest.raises(ValidationError) as caught:
        reading.remove_assignment(
            actor=lead,
            document=fresh(document),
            assignment_id=assignment.pk,
            reason="x",
            expected_revision=fresh(document).revision - 1,
        )
    assert services.STALE in caught.value.messages


# ------------------------------------------------------------------------------ acknowledging


@pytest.mark.django_db
def test_acknowledging_signs_the_request_and_records_the_event(lead, document, v1, reader, today):
    assign(lead, document, person=reader)
    request = request_of(reader, v1)
    done = ack(reader, document, v1, request_ref="req-1")
    sign_off = SignOff.objects.get(pk=done.sign_off_id)
    assert sign_off.meaning == SignOffMeaning.ACKNOWLEDGED
    assert sign_off.record_type == "documents.reading"
    assert sign_off.record_id == request.pk
    assert sign_off.signed_by_id == reader.pk
    assert done.acknowledged_at == sign_off.signed_at
    stored = fresh(request)
    assert stored.sign_off_id == sign_off.pk and stored.acknowledged_at == sign_off.signed_at
    assert signoffs.intact(sign_off)
    assert signoffs.signed(sign_off)["record"] == reading.reading_facts(fresh(document), v1)
    (event,) = AuditEvent.objects.filter(
        action="document.reading_acknowledged", object_id=str(request.pk)
    )
    assert event.object_type == "documents.readingrequest"
    assert event.actor_id == reader.pk
    assert event.after["document"] == document.pk and event.after["version"] == v1.pk
    assert event.after["sign_off"] == sign_off.pk and event.after["meaning"] == "acknowledged"
    assert list(reading.to_read(reader, today)) == []
    assert status_of(reader, v1, today) == reading.ACKNOWLEDGED_STATUS


@pytest.mark.django_db
def test_an_acknowledgement_with_the_form_digest_is_accepted(lead, document, v1, reader):
    assign(lead, document, person=reader)
    digest = services.digest_shown(reading.reading_facts(fresh(document), v1), reader)
    done = ack(reader, document, v1, shown_digest=digest)
    assert done.sign_off_id is not None


@pytest.mark.django_db
def test_a_second_acknowledgement_is_refused(lead, document, v1, reader):
    assign(lead, document, person=reader)
    ack(reader, document, v1)
    with pytest.raises(ValidationError) as caught:
        ack(reader, document, v1)
    assert reading.ACKNOWLEDGED in caught.value.messages
    assert SignOff.objects.filter(meaning=SignOffMeaning.ACKNOWLEDGED).count() == 1


@pytest.mark.django_db
def test_a_version_replaced_by_the_next_can_no_longer_be_acknowledged(
    lead, director, document, pdf, reader, start, today
):
    v1 = release(lead, director, document, pdf, "1", start)
    with at(start + timedelta(days=1)):
        assign(lead, document, person=reader)
    release(lead, director, document, pdf, "2", start + timedelta(days=2))
    with pytest.raises(ValidationError) as caught:
        ack(reader, document, v1)
    assert reading.LAPSED in caught.value.messages
    assert request_of(reader, v1).sign_off_id is None
    assert status_of(reader, v1, today) == reading.LAPSED_STATUS


@pytest.mark.django_db
def test_a_version_is_acknowledged_until_the_day_the_next_takes_effect(
    lead, director, document, pdf, reader, start
):
    v1 = release(lead, director, document, pdf, "1", start)
    with at(start + timedelta(days=1)):
        assign(lead, document, person=reader)
    release(
        lead, director, document, pdf, "2", start + timedelta(days=2), start + timedelta(days=4)
    )
    with at(start + timedelta(days=3)):
        assert ack(reader, document, v1).sign_off_id is not None


@pytest.mark.django_db
def test_a_retired_document_can_no_longer_be_acknowledged(lead, document, v1, reader, today):
    assign(lead, document, person=reader)
    current = fresh(document)
    services.retire_document(
        actor=lead,
        document=current,
        retired_on=today + timedelta(days=1),
        reason="No longer used.",
        expected_revision=current.revision,
    )
    with at(today + timedelta(days=1)):
        with pytest.raises(ValidationError) as caught:
            ack(reader, document, v1)
    assert reading.LAPSED in caught.value.messages
    assert status_of(reader, v1, today + timedelta(days=1)) == reading.LAPSED_STATUS
    assert status_of(reader, v1, today) == reading.WAITING


@pytest.mark.django_db
def test_a_request_asked_from_a_later_day_is_refused_until_then(
    lead, document, v1, make_user, today
):
    ahead = make_user("ahead", "technical")
    # Written ahead of its day (the version is in effect, the request is asked from later).
    ReadingRequest.objects.create(version=v1, person=ahead, asked_on=today + timedelta(days=2))
    assign(lead, document, person=ahead)
    assert list(reading.to_read(ahead, today)) == []
    with pytest.raises(ValidationError) as caught:
        ack(ahead, document, v1)
    assert reading.NOT_YET in caught.value.messages
    assert status_of(ahead, v1, today) == reading.LATER
    assert status_of(ahead, v1, today + timedelta(days=2)) == reading.WAITING
    with at(today + timedelta(days=2)):
        assert ack(ahead, document, v1).sign_off_id is not None


@pytest.mark.django_db
def test_someone_without_a_request_gets_not_found(lead, document, v1, reader, other_reader):
    assign(lead, document, person=reader)
    with pytest.raises(Http404):
        ack(other_reader, document, v1)
    with pytest.raises(Http404):
        ack(reader, document, Version(pk=v1.pk + 1000))
    with pytest.raises(Http404):
        reading.acknowledge(
            actor=reader,
            document=999999,
            version_id=v1.pk,
            reason="Read the version before using it.",
        )
    with pytest.raises(Http404):
        reading.acknowledge(
            actor=reader,
            document=fresh(document),
            version_id=None,
            reason="Read the version before using it.",
        )


@pytest.mark.django_db
def test_a_version_of_another_document_is_not_found(lead, document, v1, team, reader):
    other = services.create_document(
        actor=lead, number="SOP-OTHER-1", title="Other", doc_type="procedure", owner_team=team
    )
    assign(lead, document, person=reader)
    with pytest.raises(Http404):
        reading.acknowledge(
            actor=reader,
            document=other,
            version_id=v1.pk,
            reason="Read the version before using it.",
        )


@pytest.mark.django_db
def test_a_password_that_changed_since_it_was_checked_is_refused(lead, document, v1, reader):
    assign(lead, document, person=reader)
    with pytest.raises(ValidationError) as caught:
        ack(reader, document, v1, password_hash="md5$not$the-stored-hash")
    assert "confirm_password" in caught.value.error_dict
    assert request_of(reader, v1).sign_off_id is None


@pytest.mark.django_db
def test_what_was_shown_must_still_be_what_is_signed(lead, document, v1, reader):
    assign(lead, document, person=reader)
    shown = services.digest_shown(reading.reading_facts(fresh(document), v1), reader)
    User.objects.filter(pk=reader.pk).update(first_name="Renamed")
    with pytest.raises(ValidationError) as caught:
        ack(reader, document, v1, shown_digest=shown)
    assert services.SHOWN_CHANGED in caught.value.messages
    with pytest.raises(ValidationError) as caught:
        ack(reader, document, v1, shown_digest="0" * 64)
    assert services.SHOWN_CHANGED in caught.value.messages
    assert request_of(reader, v1).sign_off_id is None


@pytest.mark.django_db
def test_someone_who_lost_every_laboratory_role_cannot_acknowledge(lead, document, v1, reader):
    assign(lead, document, person=reader)
    reader.groups.clear()
    with pytest.raises(PermissionDenied):
        ack(reader, document, v1)
    assert request_of(reader, v1).sign_off_id is None


@pytest.mark.django_db
def test_an_account_that_does_not_exist_cannot_acknowledge(document, v1):
    with pytest.raises(PermissionDenied):
        reading.acknowledge(
            actor=User(pk=987654),
            document=document,
            version_id=v1.pk,
            reason="Read the version before using it.",
        )


# ------------------------------------------------------------------------------ where it stands


@pytest.mark.django_db
def test_requests_stand_at_each_status_on_a_day(
    lead, director, document, pdf, team, make_user, start, today
):
    names = ("acked", "waiting", "later", "gone", "leaver")
    people = {n: make_user(n, "technical", first_name=n.title(), last_name="Reader") for n in names}
    for n in ("acked", "waiting", "gone"):
        assign(lead, document, person=people[n])
    TeamMembership.objects.create(team=team, user=people["leaver"])
    v1 = release(lead, director, document, pdf, "1", start)
    with at(start + timedelta(days=1)):
        assign(lead, document, team=team)
        ack(people["acked"], document, v1)
    ReadingRequest.objects.create(
        version=v1, person=people["later"], asked_on=start + timedelta(days=5)
    )
    with at(start + timedelta(days=1)):
        assign(lead, document, person=people["later"])
    User.objects.filter(pk=people["gone"].pk).update(is_active=False)
    TeamMembership.objects.filter(user=people["leaver"]).delete()
    day = start + timedelta(days=2)
    found = reading.version_requests(v1, day)
    assert {r.person.username: r.status for r in found} == {
        "acked": reading.ACKNOWLEDGED_STATUS,
        "waiting": reading.WAITING,
        "later": reading.LATER,
        "gone": reading.NO_LONGER,
        "leaver": reading.NO_LONGER,
    }
    # Not yet acknowledged first, the longest waiting first, then by name.
    assert [r.status for r in found] == [
        reading.WAITING,
        reading.LATER,
        reading.ACKNOWLEDGED_STATUS,
        reading.NO_LONGER,
        reading.NO_LONGER,
    ]
    assert found[0].status_label == "Not yet acknowledged" and found[0].status_tone == "warning"
    assert reading.counts(found) == {
        reading.WAITING: 1,
        reading.LATER: 1,
        reading.ACKNOWLEDGED_STATUS: 1,
        reading.LAPSED_STATUS: 0,
        reading.NO_LONGER: 2,
    }
    assert reading.overdue_since(found[0], day) >= 0
    # The next version takes effect: what was not acknowledged lapses, whoever it was asked of.
    release(lead, director, document, pdf, "2", start + timedelta(days=3))
    after = reading.version_requests(fresh(v1), start + timedelta(days=3))
    assert reading.counts(after) == {
        reading.WAITING: 0,
        reading.LATER: 0,
        reading.ACKNOWLEDGED_STATUS: 1,
        reading.LAPSED_STATUS: 4,
        reading.NO_LONGER: 0,
    }
    # And on the day before, it was still as it stood.
    before = reading.version_requests(fresh(v1), start + timedelta(days=2))
    assert reading.counts(before)[reading.LAPSED_STATUS] == 0


@pytest.mark.django_db
def test_the_to_read_list_is_the_persons_own_waiting_requests(
    lead, document, v1, reader, other_reader, today
):
    assign(lead, document, person=reader)
    assign(lead, document, person=other_reader)
    assert [r.person_id for r in reading.to_read(reader, today)] == [reader.pk]
    ack(other_reader, document, v1)
    assert list(reading.to_read(other_reader, today)) == []
    assert reading.own_request(other_reader, v1).sign_off_id is not None
    assert reading.own_request(User(pk=0), v1) is None


@pytest.mark.django_db
def test_an_account_that_cannot_sign_in_or_read_is_no_longer_asked(
    lead, document, v1, reader, today
):
    assign(lead, document, person=reader)
    User.objects.filter(pk=reader.pk).update(is_active=False)
    assert status_of(reader, v1, today) == reading.NO_LONGER
    User.objects.filter(pk=reader.pk).update(is_active=True)
    assert status_of(reader, v1, today) == reading.WAITING
    reader.groups.clear()
    assert status_of(reader, v1, today) == reading.NO_LONGER


# ------------------------------------------------------------------------------ database guards


@pytest.fixture
def asked(lead, document, v1, reader):
    assignment, _ = assign(lead, document, person=reader)
    return assignment, request_of(reader, v1)


def refused(match, sql_or_call):
    with pytest.raises(DatabaseError, match=match):
        with transaction.atomic():
            sql_or_call()


@pytest.mark.django_db
def test_an_assignment_is_never_deleted_or_retargeted(asked, team, other_reader):
    assignment, _ = asked
    refused(
        "cannot be deleted", lambda: ReadingAssignment.objects.filter(pk=assignment.pk).delete()
    )
    refused(
        "cannot be changed",
        lambda: ReadingAssignment.objects.filter(pk=assignment.pk).update(person=other_reader),
    )
    refused(
        "cannot be changed",
        lambda: ReadingAssignment.objects.filter(pk=assignment.pk).update(person=None, team=team),
    )
    assert fresh(assignment).person_id == assignment.person_id


@pytest.mark.django_db
def test_a_removed_assignment_cannot_be_changed(lead, document, asked):
    assignment, _ = asked
    removed = remove(lead, document, assignment, reason="First reason.")
    refused(
        "removed reading assignment cannot be changed",
        lambda: ReadingAssignment.objects.filter(pk=removed.pk).update(
            removal_reason="Another reason."
        ),
    )
    refused(
        "removed reading assignment cannot be changed",
        lambda: ReadingAssignment.objects.filter(pk=removed.pk).update(removed_at=None),
    )


@pytest.mark.django_db
def test_a_request_is_never_deleted_or_moved(asked, other_reader, today):
    _, request = asked
    refused("cannot be deleted", lambda: ReadingRequest.objects.filter(pk=request.pk).delete())
    refused(
        "cannot be changed",
        lambda: ReadingRequest.objects.filter(pk=request.pk).update(person=other_reader),
    )
    refused(
        "cannot be changed",
        lambda: ReadingRequest.objects.filter(pk=request.pk).update(
            asked_on=today + timedelta(days=1)
        ),
    )


@pytest.mark.django_db
def test_a_request_needs_a_version_with_an_effective_date_and_not_before_it(
    lead, director, document, pdf, v1, reader, other_reader, start, today
):
    refused(
        "from the day it takes effect",
        lambda: ReadingRequest.objects.create(
            version=v1, person=reader, asked_on=v1.effective_from - timedelta(days=1)
        ),
    )
    with at(today):
        current = fresh(document)
        v2 = services.add_version(
            actor=lead,
            document=current,
            label="2",
            change_summary="Change.",
            upload=pdf,
            expected_revision=current.revision,
        )
    # A draft has no effective date.
    refused(
        "from the day it takes effect",
        lambda: ReadingRequest.objects.create(version=v2, person=reader, asked_on=today),
    )
    ok = ReadingRequest.objects.create(version=v1, person=reader, asked_on=v1.effective_from)
    assert ok.pk is not None


def sign_for(request, version, document, *, signer, meaning, record_id=None, record_type=None):
    with transaction.atomic():
        return signoffs.sign(
            signer=signer,
            meaning=meaning,
            record_type=record_type or reading.SIGNED_RECORD,
            record_id=request.pk if record_id is None else record_id,
            facts=reading.reading_facts(document, version),
        )


@pytest.mark.django_db
@pytest.mark.parametrize("flaw", ["person", "meaning", "record", "type", "time"])
def test_a_request_takes_only_its_own_acknowledgement(
    asked, document, v1, reader, other_reader, flaw
):
    _, request = asked
    kwargs = {"signer": reader, "meaning": SignOffMeaning.ACKNOWLEDGED}
    if flaw == "person":
        kwargs["signer"] = other_reader
    if flaw == "meaning":
        kwargs["meaning"] = SignOffMeaning.REVIEWED
    if flaw == "record":
        kwargs["record_id"] = request.pk + 1000
    if flaw == "type":
        kwargs["record_type"] = "documents.version"
    sign_off = sign_for(request, fresh(v1), fresh(document), **kwargs)
    moment = sign_off.signed_at + (timedelta(seconds=1) if flaw == "time" else timedelta())
    refused(
        "acknowledged by its person",
        lambda: ReadingRequest.objects.filter(pk=request.pk).update(
            sign_off=sign_off, acknowledged_at=moment
        ),
    )
    assert fresh(request).sign_off_id is None


@pytest.mark.django_db
def test_a_sign_off_of_another_version_is_refused(
    lead, director, document, pdf, asked, reader, v1, today
):
    _, request = asked
    v2 = release(lead, director, document, pdf, "2", today, effective=today + timedelta(days=1))
    sign_off = sign_for(
        request,
        v2,
        fresh(document),
        signer=reader,
        meaning=SignOffMeaning.ACKNOWLEDGED,
    )
    refused(
        "acknowledged by its person",
        lambda: ReadingRequest.objects.filter(pk=request.pk).update(
            sign_off=sign_off, acknowledged_at=sign_off.signed_at
        ),
    )


@pytest.mark.django_db
def test_an_acknowledgement_cannot_be_changed(asked, document, v1, reader, lead):
    _, request = asked
    done = ack(reader, document, v1)
    refused(
        "acknowledgement cannot be changed",
        lambda: ReadingRequest.objects.filter(pk=request.pk).update(
            acknowledged_at=done.acknowledged_at + timedelta(seconds=1)
        ),
    )
    other = sign_for(
        request,
        fresh(v1),
        fresh(document),
        signer=reader,
        meaning=SignOffMeaning.ACKNOWLEDGED,
    )
    refused(
        "acknowledgement cannot be changed",
        lambda: ReadingRequest.objects.filter(pk=request.pk).update(
            sign_off=other, acknowledged_at=other.signed_at
        ),
    )
    assert fresh(request).sign_off_id == done.sign_off_id


@pytest.mark.django_db
def test_a_request_cannot_be_inserted_already_acknowledged(
    document, v1, reader, other_reader, lead
):
    assign(lead, document, person=reader)
    request = request_of(reader, v1)
    done = ack(reader, document, v1)
    refused(
        "acknowledged after it is asked",
        lambda: ReadingRequest.objects.create(
            version=v1,
            person=other_reader,
            asked_on=v1.effective_from,
            sign_off=done.sign_off,
            acknowledged_at=done.acknowledged_at,
        ),
    )
    assert request.pk is not None
