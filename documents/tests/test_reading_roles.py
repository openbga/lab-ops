"""Documents assigned for reading to a laboratory role, through the services: assigning and
removing, who the holders of the role are, someone given the role later (every path that writes a
role membership), a role taken away, and the demonstration seed. Synthetic data only."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client as HttpClient
from django.urls import reverse

from accounts.roles import ROLE_LABELS, ROLES
from accounts.setup import setup_lab
from clients.models import Client
from core.models import AuditEvent
from documents import reading, services
from documents.models import ReadingAssignment, ReadingRequest
from tests.test_review_controlled_documents import document_demo_commands  # noqa: F401

from .test_reading_requests import (
    asked_people,
    assign,
    events,
    release,
    remove,
    request_of,
    status_of,
)
from .test_reviews import fresh

# ------------------------------------------------------------------------------ fixtures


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
def v1(lead, director, document, pdf, today):
    return release(lead, director, document, pdf, "1", today - timedelta(days=30))


@pytest.fixture
def reader(make_user):
    return make_user("reader", "technical", first_name="Test", last_name="Technician")


@pytest.fixture
def newcomer(make_user):
    """Staff with no role yet."""
    return make_user("newcomer", first_name="New", last_name="Comer")


def assign_role(actor, document, role, revision=None):
    current = fresh(document)
    return reading.assign(
        actor=actor,
        document=current,
        expected_revision=current.revision if revision is None else revision,
        role=role,
        reason="The assignee uses this document in their work.",
    )


def group_of(role):
    return Group.objects.get_or_create(name=role)[0]


def retire(lead, document, today, days=1):
    current = fresh(document)
    services.retire_document(
        actor=lead,
        document=current,
        retired_on=today + timedelta(days=days),
        reason="Superseded.",
        expected_revision=current.revision,
    )


def asked_events(document):
    return events(document, "document.reading_asked")


# ------------------------------------------------------------------------------ assigning


@pytest.mark.django_db
def test_assigning_a_role_asks_its_holders_and_records_the_role(
    lead, director, document, v1, reader, today
):
    revision = fresh(document).revision
    assignment, asked = assign_role(lead, document, "technical")
    assert fresh(document).revision == revision + 1
    assert assignment.role == "technical"
    assert assignment.team_id is None and assignment.person_id is None
    # The director holds the technical role too.
    assert asked == {v1.pk: sorted([reader.pk, director.pk])}
    assert asked_people(v1) == {reader.pk, director.pk}
    assert all(r.asked_on == today for r in ReadingRequest.objects.filter(version=v1))
    (assigned,) = events(document, "document.reading_assigned")
    assert assigned.actor_id == lead.pk
    assert assigned.after == {
        "assignment": assignment.pk,
        "person": None,
        "team": None,
        "role": "technical",
        "name": ROLE_LABELS["technical"],
    }
    (asked_event,) = asked_events(document)
    assert asked_event.after["because"] == "assigned"
    assert asked_event.after["assignment"] == assignment.pk


@pytest.mark.django_db
def test_team_and_person_payloads_have_no_role_key(lead, document, team, reader):
    assign(lead, document, team=team)
    assign(lead, document, person=reader)
    payloads = [e.after for e in events(document, "document.reading_assigned")]
    assert len(payloads) == 2 and all("role" not in payload for payload in payloads)


@pytest.mark.django_db
@pytest.mark.parametrize("role", ROLES)
def test_every_laboratory_role_can_be_assigned(lead, document, role):
    assignment, _ = assign_role(lead, document, role)
    assert assignment.role == role
    (event,) = events(document, "document.reading_assigned")
    assert event.after["role"] == role and event.after["name"] == ROLE_LABELS[role]


@pytest.mark.django_db
@pytest.mark.parametrize("other", ["team", "person", "both"])
def test_a_role_with_another_target_is_refused(lead, document, team, reader, other):
    kwargs = {}
    if other in ("team", "both"):
        kwargs["team"] = team
    if other in ("person", "both"):
        kwargs["person"] = reader
    current = fresh(document)
    with pytest.raises(ValidationError) as caught:
        reading.assign(
            actor=lead,
            document=current,
            expected_revision=current.revision,
            role="technical",
            **kwargs,
        )
    assert reading.ASSIGN_ONE in caught.value.messages
    assert ReadingAssignment.objects.count() == 0
    assert fresh(document).revision == current.revision


@pytest.mark.django_db
def test_no_target_at_all_is_refused_with_the_new_message(lead, document):
    with pytest.raises(ValidationError) as caught:
        assign_role(lead, document, "")
    assert caught.value.messages == [reading.ASSIGN_NONE]


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["janitor", "Technical", "technical "])
def test_an_unknown_role_is_refused(lead, document, role):
    with pytest.raises(ValidationError) as caught:
        assign_role(lead, document, role)
    assert caught.value.message_dict == {"role": [reading.CHOOSE_ROLE]}
    assert ReadingAssignment.objects.count() == 0


@pytest.mark.django_db
def test_the_same_role_is_not_assigned_twice_but_again_after_removal(lead, document):
    first, _ = assign_role(lead, document, "technical")
    with pytest.raises(ValidationError) as caught:
        assign_role(lead, document, "technical")
    assert caught.value.message_dict == {"role": [reading.ASSIGNED_ROLE]}
    assign_role(lead, document, "supervisor")  # another role is fine
    remove(lead, document, first)
    second, _ = assign_role(lead, document, "technical")
    assert second.pk != first.pk
    assert ReadingAssignment.objects.filter(role="technical").count() == 2


@pytest.mark.django_db
@pytest.mark.parametrize("retired_in", [0, 5])
def test_a_retired_or_retiring_document_is_not_assigned_to_a_role(
    lead, document, today, retired_in
):
    retire(lead, document, today, retired_in)
    with pytest.raises(ValidationError) as caught:
        assign_role(lead, document, "technical")
    assert reading.ASSIGN_RETIRED in caught.value.messages
    assert ReadingAssignment.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["tech", "agent", "director"])
def test_only_a_supervisor_assigns_a_role(request, document, who):
    with pytest.raises(PermissionDenied):
        assign_role(request.getfixturevalue(who), document, "technical")
    assert ReadingAssignment.objects.count() == 0


@pytest.mark.django_db
def test_a_stale_revision_is_refused_for_a_role(lead, document):
    with pytest.raises(ValidationError) as caught:
        assign_role(lead, document, "technical", revision=fresh(document).revision - 1)
    assert services.STALE in caught.value.messages


@pytest.mark.django_db
def test_removing_a_role_assignment_records_the_role_before(lead, document):
    assignment, _ = assign_role(lead, document, "technical")
    revision = fresh(document).revision
    removed = remove(lead, document, assignment, reason="Not for everyone.")
    assert removed.removed_at is not None and removed.removal_reason == "Not for everyone."
    assert fresh(document).revision == revision + 1
    (event,) = events(document, "document.reading_unassigned")
    assert event.before["role"] == "technical"
    assert event.before["name"] == ROLE_LABELS["technical"]
    assert event.reason == "Not for everyone."
    assert reading.active_assignments(document).count() == 0


# ------------------------------------------------------------------------------ who is asked


@pytest.mark.django_db
def test_only_staff_holders_are_asked(
    make_user, lead, director, document, v1, reader, portal, today
):
    # A portal account with the group is not staff.
    portal.groups.add(group_of("technical"))
    assign_role(lead, document, "technical")
    assert asked_people(v1) == {reader.pk, director.pk}
    assert portal.pk not in reading.assigned_people(document)


@pytest.mark.django_db
def test_administrators_do_not_count_as_holding_other_roles(
    lead, admin, document, v1, reader, today
):
    assign_role(lead, document, "supervisor")
    assert asked_people(v1) == {lead.pk}
    assert admin.pk not in reading.assigned_people(document)
    assert [r.version_id for r in reading.to_read(admin, today)] == []


@pytest.mark.django_db
def test_the_administrator_role_asks_those_who_hold_it(lead, admin, document, v1, reader):
    assign_role(lead, document, "admin")
    assert asked_people(v1) == {admin.pk}


@pytest.mark.django_db
def test_a_person_holding_two_roles_is_asked_once(make_user, lead, document, v1):
    both = make_user("both", "technical", "client_services")
    assign_role(lead, document, "technical")
    assign_role(lead, document, "client_services")
    assert ReadingRequest.objects.filter(version=v1, person=both).count() == 1


@pytest.mark.django_db
def test_an_inactive_holder_is_asked_but_shown_as_no_longer_assigned(
    lead, document, v1, reader, today
):
    from accounts.models import User

    User.objects.filter(pk=reader.pk).update(is_active=False)
    assign_role(lead, document, "technical")
    assert reader.pk in asked_people(v1)
    assert status_of(reader, v1, today) == reading.NO_LONGER
    User.objects.filter(pk=reader.pk).update(is_active=True)
    assert status_of(reader, v1, today) == reading.WAITING


@pytest.mark.django_db
def test_the_version_in_effect_and_the_scheduled_one_are_asked_from_their_days(
    lead, director, document, pdf, v1, reader, today
):
    v2 = release(lead, director, document, pdf, "2", today, effective=today + timedelta(days=3))
    _, asked = assign_role(lead, document, "technical")
    assert set(asked) == {v1.pk, v2.pk}
    assert request_of(reader, v1).asked_on == today
    assert request_of(reader, v2).asked_on == today + timedelta(days=3)
    assert [r.version_id for r in reading.to_read(reader, today)] == [v1.pk]


@pytest.mark.django_db
def test_a_document_with_no_version_in_effect_asks_nobody(lead, document, reader):
    _, asked = assign_role(lead, document, "technical")
    assert asked == {} and ReadingRequest.objects.count() == 0
    assert asked_events(document) == []


@pytest.mark.django_db
def test_a_version_needing_no_new_reading_excuses_those_who_read_the_last(
    make_user, lead, director, document, pdf, reader, today
):
    v1 = release(lead, director, document, pdf, "1", today - timedelta(days=30))
    first, _ = assign(lead, document, person=reader)
    from .test_reading_requests import ack

    ack(reader, document, v1)
    remove(lead, document, first)
    release(lead, director, document, pdf, "2", today - timedelta(days=1), needs_reading=False)
    v2 = fresh(document).versions.get(label="2")
    fresh_tech = make_user("fresh", "technical")
    assign_role(lead, document, "technical")
    # The reader read the one before and is excused; the newcomer is asked for the version in
    # effect (the director never read the last either).
    assert asked_people(v2) == {fresh_tech.pk, director.pk}
    assert reader.pk not in asked_people(v2)


@pytest.mark.django_db
def test_people_already_asked_are_not_asked_again(lead, document, v1, reader, director):
    assign(lead, document, person=reader)
    assert ReadingRequest.objects.filter(version=v1).count() == 1
    assignment, _ = assign_role(lead, document, "technical")
    assert ReadingRequest.objects.filter(version=v1).count() == 2
    (role_event,) = [e for e in asked_events(document) if e.after["assignment"] == assignment.pk]
    assert role_event.after["people"] == [director.pk]


@pytest.mark.django_db
def test_a_new_version_asks_the_holders_when_it_is_scheduled(
    lead, director, document, pdf, v1, reader, today
):
    assign_role(lead, document, "technical")
    v2 = release(lead, director, document, pdf, "2", today, effective=today + timedelta(days=2))
    assert asked_people(v2) == {reader.pk, director.pk}


# ------------------------------------------------------------------------------ given later


def only_event(document, person):
    found = [e for e in asked_events(document) if person.pk in e.after["people"]]
    assert len(found) == 1
    return found[0]


@pytest.fixture
def assigned(lead, document, v1, reader):
    assignment, _ = assign_role(lead, document, "technical")
    return assignment


@pytest.mark.django_db
def test_a_role_given_in_code_without_an_actor_asks_in_the_same_transaction(
    document, v1, assigned, newcomer, today
):
    newcomer.groups.add(group_of("technical"))
    request = request_of(newcomer, v1)
    assert request.asked_on == today
    event = only_event(document, newcomer)
    assert event.actor_id == newcomer.pk
    assert event.reason == reading.ROLE_GIVEN_WITHOUT_ACTOR
    assert event.after["because"] == "role" and event.after["roles"] == ["technical"]
    assert event.after["version"] == v1.pk and event.after["people"] == [newcomer.pk]
    assert event.after["asked_on"] == today.isoformat()


@pytest.mark.django_db
def test_a_role_given_from_the_group_side_asks_each_account(
    make_user, document, v1, assigned, newcomer
):
    second = make_user("second", first_name="Second", last_name="Comer")
    group_of("technical").user_set.add(newcomer, second)
    assert {newcomer.pk, second.pk} <= asked_people(v1)
    for person in (newcomer, second):
        event = only_event(document, person)
        # One event per account, each by that account.
        assert event.actor_id == person.pk and event.after["people"] == [person.pk]
        assert event.reason == reading.ROLE_GIVEN_WITHOUT_ACTOR


@pytest.fixture
def owner(make_user):
    return make_user("owner", "admin", is_staff=True, is_superuser=True)


def http_for(user):
    http = HttpClient()
    http.force_login(user)
    return http


def page_data(form, **changes):
    """The values a Django form was drawn with, as the browser posts them, changed."""
    data = {}
    for name, field in form.fields.items():
        if field.disabled or name.startswith("confirm_"):
            continue
        value = form[name].value()
        if value is None or value is False:
            continue
        if isinstance(value, (list, tuple)):
            data[name] = [getattr(v, "pk", v) for v in value]
        elif value is True:
            data[name] = "on"
        else:
            data[name] = getattr(value, "pk", value)
    data.update(changes)
    return data


@pytest.mark.django_db
def test_a_role_given_on_the_account_page_asks_and_names_the_administrator(
    owner, document, v1, assigned, newcomer
):
    http = http_for(owner)
    url = reverse("admin:accounts_user_change", args=[newcomer.pk])
    form = http.get(url).context["adminform"].form
    technical = group_of("technical")
    response = http.post(url, page_data(form, groups=[technical.pk]))
    assert response.status_code == 302, response.content.decode()[:2000]
    assert newcomer.groups.filter(name="technical").exists()
    event = only_event(document, newcomer)
    assert event.actor_id == owner.pk
    assert event.reason == reading.READING_DELIVERY_REASON
    assert event.after["because"] == "role" and event.after["roles"] == ["technical"]
    assert request_of(newcomer, v1).asked_on == services.laboratory_today()


@pytest.mark.django_db
def test_saving_the_account_page_again_asks_nobody_twice(owner, document, v1, assigned, reader):
    http = http_for(owner)
    url = reverse("admin:accounts_user_change", args=[reader.pk])
    form = http.get(url).context["adminform"].form
    before = ReadingRequest.objects.count()
    assert http.post(url, page_data(form, first_name="Pat")).status_code == 302
    assert ReadingRequest.objects.count() == before


@pytest.mark.django_db
def test_a_new_account_created_with_a_role_is_asked(owner, document, v1, assigned):
    from accounts.models import User

    http = http_for(owner)
    data = {
        "username": "created",
        "email": "created@example.invalid",
        "usable_password": "true",
        "password1": "an-unrelated-long-secret-77",
        "password2": "an-unrelated-long-secret-77",
        "groups": [group_of("technical").pk],
    }
    response = http.post(reverse("admin:accounts_user_add"), data)
    assert response.status_code == 302, response.content.decode()[:2000]
    created = User.objects.get(username="created")
    assert request_of(created, v1).asked_on == services.laboratory_today()
    event = only_event(document, created)
    assert event.actor_id == owner.pk and event.after["roles"] == ["technical"]


@pytest.mark.django_db
def test_setup_lab_giving_an_existing_account_a_role_asks_it(document, v1, assigned, newcomer):
    setup_lab(lab_name="Example Laboratory", username="newcomer", roles=["technical"])
    assert newcomer.groups.filter(name="technical").exists()
    assert request_of(newcomer, v1) is not None
    event = only_event(document, newcomer)
    assert event.after["because"] == "role" and event.after["roles"] == ["technical"]


@pytest.mark.django_db
def test_a_role_given_for_a_retired_document_asks_nothing(
    lead, document, v1, assigned, newcomer, today
):
    retire(lead, document, today)
    newcomer.groups.add(group_of("technical"))
    assert newcomer.pk not in asked_people(v1)


@pytest.mark.django_db
def test_a_role_given_after_the_assignment_was_removed_asks_nothing(
    lead, document, v1, assigned, newcomer
):
    remove(lead, document, assigned)
    newcomer.groups.add(group_of("technical"))
    assert newcomer.pk not in asked_people(v1)


@pytest.mark.django_db
def test_a_group_that_is_not_a_laboratory_role_asks_nothing(document, v1, assigned, newcomer):
    before = ReadingRequest.objects.count()
    newcomer.groups.add(Group.objects.create(name="Night shift"))
    Group.objects.get(name="Night shift").user_set.add(newcomer)
    assert ReadingRequest.objects.count() == before


@pytest.mark.django_db
def test_a_role_nobody_assigned_asks_nothing(document, v1, assigned, newcomer):
    before = ReadingRequest.objects.count()
    newcomer.groups.add(group_of("supervisor"))
    assert ReadingRequest.objects.count() == before


@pytest.mark.django_db
def test_someone_given_the_role_twice_is_asked_once(document, v1, assigned, newcomer):
    technical = group_of("technical")
    newcomer.groups.add(technical)
    newcomer.groups.remove(technical)
    newcomer.groups.add(technical)
    assert ReadingRequest.objects.filter(version=v1, person=newcomer).count() == 1
    assert len([e for e in asked_events(document) if newcomer.pk in e.after["people"]]) == 1


@pytest.mark.django_db
def test_a_portal_account_given_the_role_is_not_asked(document, v1, assigned, portal, today):
    portal.groups.add(group_of("technical"))
    assert portal.pk not in asked_people(v1)


@pytest.mark.django_db
def test_a_role_given_asks_for_the_scheduled_version_from_its_day(
    lead, director, document, pdf, v1, assigned, newcomer, today
):
    v2 = release(lead, director, document, pdf, "2", today, effective=today + timedelta(days=4))
    newcomer.groups.add(group_of("technical"))
    assert request_of(newcomer, v1).asked_on == today
    assert request_of(newcomer, v2).asked_on == today + timedelta(days=4)


# ------------------------------------------------------------------------------ taken away


@pytest.mark.django_db
def test_a_role_taken_away_leaves_the_request_no_longer_assigned(
    document, v1, assigned, reader, today
):
    assert [r.version_id for r in reading.to_read(reader, today)] == [v1.pk]
    reader.groups.remove(group_of("technical"))
    assert status_of(reader, v1, today) == reading.NO_LONGER
    assert list(reading.to_read(reader, today)) == []
    assert ReadingRequest.objects.filter(person=reader, version=v1).exists()


@pytest.mark.django_db
def test_a_role_taken_away_but_the_document_assigned_by_name_keeps_the_request(
    lead, document, v1, assigned, reader, today
):
    assign(lead, document, person=reader)
    reader.groups.set([group_of("client_services")])  # still staff with a role, not technical
    assert status_of(reader, v1, today) == reading.WAITING
    assert [r.version_id for r in reading.to_read(reader, today)] == [v1.pk]


@pytest.mark.django_db
def test_a_role_taken_away_but_the_document_assigned_to_their_team_keeps_the_request(
    lead, document, team, v1, assigned, reader, today
):
    from teams.models import TeamMembership

    assign(lead, document, team=team)
    TeamMembership.objects.create(team=team, user=reader)
    reader.groups.set([group_of("client_services")])
    assert status_of(reader, v1, today) == reading.WAITING
    assert [r.version_id for r in reading.to_read(reader, today)] == [v1.pk]


@pytest.mark.django_db
def test_a_role_taken_away_but_another_assigned_role_held_keeps_the_request(
    lead, director, document, v1, assigned, reader, today
):
    assign_role(lead, document, "client_services")
    reader.groups.set([group_of("client_services")])
    # The director still holds technical. Each request must use its own reader's roles.
    assert reading.assigned_people(document) == {reader.pk, director.pk}
    requests = reading.version_requests(fresh(v1), today)
    assert {r.person_id: r.status for r in requests} == {
        reader.pk: reading.WAITING,
        director.pk: reading.WAITING,
    }


@pytest.mark.django_db
def test_a_removed_role_assignment_leaves_the_to_read_list(
    lead, document, v1, assigned, reader, today
):
    remove(lead, document, assigned)
    assert status_of(reader, v1, today) == reading.NO_LONGER
    assert list(reading.to_read(reader, today)) == []


# ------------------------------------------------------------------------------ seed


@pytest.mark.django_db
def test_the_demonstration_assigns_the_manual_to_technical_staff_and_asks_nobody(
    document_demo_commands,  # noqa: F811
):
    document_demo_commands("seed_demo", announce_accounts=True)
    from documents.models import Document

    manual = Document.objects.get(number="EXT-ANA-002")
    (assignment,) = reading.active_assignments(manual)
    assert assignment.role == "technical"
    assert assignment.team_id is None and assignment.person_id is None
    assert not ReadingRequest.objects.filter(version__document=manual).exists()
    assert not AuditEvent.objects.filter(
        action="document.reading_asked",
        object_type="documents.document",
        object_id=str(manual.pk),
    ).exists()
    (event,) = AuditEvent.objects.filter(
        action="document.reading_assigned",
        object_type="documents.document",
        object_id=str(manual.pk),
    )
    assert event.after["role"] == "technical" and event.after["name"] == "Technical staff"


_ = Client  # the portal fixture builds its client through clients.models
