"""Documents assigned for reading to a laboratory role, through the test client: the assign form's
role field, the Reading panel, the remove form and the history, and who may use them. Synthetic
data only."""

import re
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from accounts.roles import ROLE_LABELS, ROLES
from documents import reading, services
from documents.models import ReadingAssignment, ReadingRequest
from teams.models import TeamMembership

from .test_reading_requests import assign, remove, request_of
from .test_reading_roles import assign_role
from .test_reviews import fresh


def url(name, *args):
    return reverse(f"documents:{name}", args=args)


def messages_of(response):
    return [str(m) for m in response.context["messages"]]


def assign_post(client, document, **data):
    return client.post(
        url("reading-assign", document.pk),
        {
            "expected_revision": fresh(document).revision,
            "reason": "The assignee needs the current procedure.",
            **data,
        },
        follow=True,
    )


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
    from .test_reading_requests import release

    return release(lead, director, document, pdf, "1", today - timedelta(days=30))


@pytest.fixture
def reader(make_user):
    return make_user("reader", "technical", first_name="Test", last_name="Technician")


@pytest.fixture
def other_reader(make_user):
    return make_user("reader2", "client_services", first_name="Other", last_name="Reader")


def as_user(client, user):
    client.force_login(user)
    return client


def options_of(html, name):
    """The (value, label) pairs of the select called `name`."""
    select = re.search(rf'<select[^>]*name="{name}".*?</select>', html, re.S)
    assert select is not None
    return [
        (value, " ".join(label.split()))
        for value, label in re.findall(r'<option value="([^"]*)"[^>]*>(.*?)</option>', select[0])
    ]


# ------------------------------------------------------------------------------ assign form


@pytest.mark.django_db
def test_the_assign_form_offers_no_role_and_the_five_role_labels(client, lead, document):
    answer = as_user(client, lead).get(url("reading-assign", document.pk))
    assert answer.status_code == 200
    options = options_of(answer.content.decode(), "role")
    assert options[0] == ("", "No role")
    assert [label for _, label in options[1:]] == [ROLE_LABELS[role] for role in ROLES]
    assert [value for value, _ in options[1:]] == list(ROLES)
    assert [label for _, label in options[1:]] == [
        "Administrator",
        "Supervisor",
        "Client services",
        "Account manager",
        "Technical staff",
    ]


@pytest.mark.django_db
def test_a_supervisor_assigns_a_role_and_is_told_how_many_are_asked(
    client, lead, director, document, v1, reader
):
    as_user(client, lead)
    answer = assign_post(client, document, role="technical")
    assert answer.redirect_chain == [(url("detail", document.pk), 302)]
    assert messages_of(answer) == ["Assigned for reading. 2 people are asked."]
    stored = ReadingAssignment.objects.get()
    assert stored.role == "technical" and stored.added_by_id == lead.pk
    assert request_of(reader, v1).asked_on == services.laboratory_today()


@pytest.mark.django_db
def test_the_assign_form_refuses_a_role_with_a_team_or_a_person(
    client, lead, document, team, reader
):
    as_user(client, lead)
    with_team = assign_post(client, document, team=team.pk, role="technical")
    assert with_team.status_code == 200 and reading.ASSIGN_ONE in with_team.content.decode()
    with_person = assign_post(client, document, person=reader.pk, role="technical")
    assert with_person.status_code == 200 and reading.ASSIGN_ONE in with_person.content.decode()
    assert ReadingAssignment.objects.count() == 0


@pytest.mark.django_db
def test_the_assign_form_refuses_an_unknown_role_with_the_field_error(client, lead, document):
    answer = assign_post(as_user(client, lead), document, role="janitor")
    assert answer.status_code == 200
    assert answer.context["form"].errors["role"] == [reading.CHOOSE_ROLE]
    assert ReadingAssignment.objects.count() == 0


@pytest.mark.django_db
def test_the_assign_form_still_refuses_none_at_all(client, lead, document):
    answer = assign_post(as_user(client, lead), document, role="")
    assert reading.ASSIGN_NONE in answer.content.decode()


@pytest.mark.django_db
def test_assigning_the_same_role_twice_shows_the_field_error(client, lead, document):
    as_user(client, lead)
    assign_post(client, document, role="technical")
    answer = assign_post(client, document, role="technical")
    assert answer.status_code == 200
    assert reading.ASSIGNED_ROLE in answer.content.decode()
    assert ReadingAssignment.objects.count() == 1


@pytest.mark.django_db
def test_a_stale_assign_form_with_a_role_is_drawn_again(client, lead, document, reader):
    as_user(client, lead)
    drawn = fresh(document).revision
    assign(lead, document, person=reader)
    answer = client.post(
        url("reading-assign", document.pk),
        {
            "reason": "This role uses the documented procedure.",
            "expected_revision": drawn,
            "role": "technical",
        },
    )
    assert answer.status_code == 200 and services.STALE in answer.content.decode()
    assert not ReadingAssignment.objects.filter(role="technical").exists()


@pytest.mark.django_db
def test_a_retired_document_is_not_assigned_to_a_role_on_the_form(client, lead, document, today):
    as_user(client, lead)
    current = fresh(document)
    services.retire_document(
        actor=lead,
        document=current,
        retired_on=today + timedelta(days=1),
        reason="Superseded.",
        expected_revision=current.revision,
    )
    answer = client.post(
        url("reading-assign", document.pk),
        {
            "reason": "This role uses the documented procedure.",
            "expected_revision": fresh(document).revision,
            "role": "technical",
        },
        follow=True,
    )
    assert answer.status_code == 200
    assert reading.ASSIGN_RETIRED in answer.context["form"].errors["__all__"]
    assert ReadingAssignment.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["tech", "agent", "director", "policy_approver"])
def test_only_a_supervisor_reaches_the_forms_for_a_role_assignment(
    request, client, lead, document, v1, who
):
    assignment, _ = assign_role(lead, document, "technical")
    as_user(client, request.getfixturevalue(who))
    revision = fresh(document).revision
    assert client.get(url("reading-assign", document.pk)).status_code == 403
    posted = client.post(
        url("reading-assign", document.pk),
        {
            "reason": "This role uses the documented procedure.",
            "expected_revision": revision,
            "role": "supervisor",
        },
    )
    assert posted.status_code == 403
    removal = url("reading-remove", document.pk, assignment.pk)
    assert client.get(removal).status_code == 403
    assert client.post(removal, {"reason": "x", "expected_revision": revision}).status_code == 403
    assert ReadingAssignment.objects.count() == 1
    assert ReadingAssignment.objects.get().removed_at is None


@pytest.mark.django_db
def test_the_forms_are_not_found_for_a_role_while_the_module_is_off(client, lead, document):
    assignment, _ = assign_role(lead, document, "technical")
    from core.models import LabModule

    LabModule.objects.filter(key="documents").update(is_enabled=False)
    as_user(client, lead)
    revision = fresh(document).revision
    assert client.get(url("reading-assign", document.pk)).status_code == 404
    assert (
        client.post(
            url("reading-assign", document.pk),
            {
                "reason": "This role uses the documented procedure.",
                "expected_revision": revision,
                "role": "admin",
            },
        ).status_code
        == 404
    )
    removal = url("reading-remove", document.pk, assignment.pk)
    assert client.get(removal).status_code == 404
    assert ReadingAssignment.objects.count() == 1


@pytest.mark.django_db
def test_a_role_assignment_of_another_document_is_not_found_on_the_remove_form(
    client, lead, team, document
):
    other = services.create_document(
        actor=lead, number="SOP-OTHER-1", title="Other", doc_type="procedure", owner_team=team
    )
    foreign, _ = assign_role(lead, other, "technical")
    as_user(client, lead)
    removal = url("reading-remove", document.pk, foreign.pk)
    assert client.get(removal).status_code == 404
    posted = client.post(removal, {"reason": "x", "expected_revision": fresh(document).revision})
    assert posted.status_code == 404
    assert ReadingAssignment.objects.get(pk=foreign.pk).removed_at is None


# ------------------------------------------------------------------------------ panel, remove


def panel_rows(html):
    """The text of each assignment name cell in the Reading panel."""
    return [
        " ".join(re.sub(r"<[^>]+>", " ", cell).split())
        for cell in re.findall(r'<th scope="row" class="vr-wrap">(.*?)</th>', html, re.S)
    ]


@pytest.mark.django_db
def test_the_panel_lists_teams_then_roles_then_people_with_the_kind(
    client, lead, document, team, reader
):
    assign(lead, document, person=reader)
    assign_role(lead, document, "technical")
    assign(lead, document, team=team)
    assign_role(lead, document, "client_services")
    page = as_user(client, lead).get(url("detail", document.pk))
    rows = panel_rows(page.content.decode())
    assert rows == [
        "Chemistry (team)",
        "Technical staff (role)",
        "Client services (role)",
        "Test Technician",
    ]
    assert [(a.kind, a.name) for a in page.context["assigned"]] == [
        ("team", "Chemistry"),
        ("role", "Technical staff"),
        ("role", "Client services"),
        ("person", "Test Technician"),
    ]


@pytest.mark.django_db
def test_the_panel_names_the_role_as_it_is_labelled_and_offers_its_removal(
    client, lead, director, document, v1
):
    assignment, _ = assign_role(lead, document, "technical")
    html = as_user(client, lead).get(url("detail", document.pk)).content.decode()
    assert "Technical staff" in html and "(role)" in html
    assert f'href="{url("reading-remove", document.pk, assignment.pk)}"' in html
    as_approver = as_user(client, director).get(url("detail", document.pk)).content.decode()
    assert "Technical staff" in as_approver and "(role)" in as_approver
    assert url("reading-remove", document.pk, assignment.pk) not in as_approver


@pytest.mark.django_db
def test_the_remove_form_shows_the_role_kind_and_removal_works(
    client, lead, director, document, v1, reader
):
    assignment, _ = assign_role(lead, document, "technical")
    as_user(client, lead)
    removal = url("reading-remove", document.pk, assignment.pk)
    form = client.get(removal)
    assert form.status_code == 200
    assert form.context["assignment"].kind == "role"
    html = " ".join(re.sub(r"<[^>]+>", " ", form.content.decode()).split())
    assert "Assigned to Technical staff (role)" in html
    answer = client.post(
        removal,
        {"reason": "Not for the technical staff.", "expected_revision": fresh(document).revision},
        follow=True,
    )
    assert answer.redirect_chain == [(url("detail", document.pk), 302)]
    assert messages_of(answer) == ["Assignment removed. Requests already made stay on record."]
    stored = ReadingAssignment.objects.get(pk=assignment.pk)
    assert stored.removed_at is not None
    assert ReadingRequest.objects.filter(person=reader, version=v1).exists()
    again = client.get(removal, follow=True)
    assert reading.ALREADY_REMOVED in messages_of(again)


@pytest.mark.django_db
def test_the_assign_form_lists_roles_in_assigned_now(client, lead, document, team):
    assign_role(lead, document, "technical")
    assign(lead, document, team=team)
    html = as_user(client, lead).get(url("reading-assign", document.pk)).content.decode()
    flat = " ".join(re.sub(r"<[^>]+>", " ", html).split())
    assert "Assigned now Chemistry (team), Technical staff (role)" in flat.replace(" ,", ",")


@pytest.mark.django_db
def test_a_stale_remove_form_for_a_role_is_drawn_again(client, lead, document, other_reader):
    assignment, _ = assign_role(lead, document, "technical")
    as_user(client, lead)
    drawn = fresh(document).revision
    assign(lead, document, person=other_reader)
    answer = client.post(
        url("reading-remove", document.pk, assignment.pk),
        {"reason": "Left.", "expected_revision": drawn},
    )
    assert answer.status_code == 200 and services.STALE in answer.content.decode()
    assert ReadingAssignment.objects.get(pk=assignment.pk).removed_at is None


@pytest.mark.django_db
def test_a_role_taken_away_shows_in_the_reading_panel_and_the_readers_list(
    client, lead, director, document, v1, reader
):
    assign_role(lead, document, "technical")
    reader.groups.set([Group.objects.get_or_create(name="client_services")[0]])
    page = as_user(client, lead).get(url("detail", document.pk))
    (row,) = page.context["reading_rows"]
    assert row["counts"][reading.NO_LONGER] == 1
    assert list(as_user(client, reader).get(url("to-read")).context["page_obj"]) == []


@pytest.mark.django_db
def test_someone_given_the_role_later_finds_the_document_on_their_to_read_list(
    client, lead, document, v1, make_user
):
    assign_role(lead, document, "technical")
    newcomer = make_user("newcomer", first_name="New", last_name="Comer")
    newcomer.groups.add(Group.objects.get(name="technical"))
    answer = as_user(client, newcomer).get(url("to-read"))
    rows = list(answer.context["page_obj"])
    assert [r.version_id for r in rows] == [v1.pk]
    assert url("acknowledge", document.pk, v1.pk).encode() in answer.content


@pytest.mark.django_db
def test_membership_of_a_team_still_covers_a_reader_after_the_role_is_taken_away(
    client, lead, document, team, v1, reader
):
    assign_role(lead, document, "technical")
    assign(lead, document, team=team)
    TeamMembership.objects.create(team=team, user=reader)
    reader.groups.set([Group.objects.get_or_create(name="client_services")[0]])
    # The team still covers them: they stay on the list.
    rows = list(as_user(client, reader).get(url("to-read")).context["page_obj"])
    assert [r.version_id for r in rows] == [v1.pk]


# ------------------------------------------------------------------------------ history


@pytest.mark.django_db
def test_the_history_names_the_role_assignment_and_its_removal(
    client, lead, director, document, v1, reader
):
    assignment, _ = assign_role(lead, document, "technical")
    remove(lead, document, assignment, reason="Moved on.")
    html = as_user(client, lead).get(url("detail", document.pk)).content.decode()
    flat = " ".join(re.sub(r"<[^>]+>", " ", html).split())
    assert "Assigned for reading" in flat
    assert "Technical staff (role)" in flat
    assert "Assignment for reading removed" in flat
    assert flat.count("Technical staff (role)") >= 2
    assert "Moved on." in flat
    assert "People asked to read" in flat
