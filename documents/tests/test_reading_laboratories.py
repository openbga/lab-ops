"""Reading targets, live team changes and reporting by performing laboratory."""

import csv
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse

from core import signoffs
from documents import reading, services
from documents.models import ReadingAssignment, ReadingRequest
from locations.models import PerformingLaboratory
from teams.models import Team
from teams.services import add_member, remove_member, update_team

from .test_concurrency import in_thread
from .test_reading_requests import ack, asked_people, assign, release, status_of
from .test_reading_roles import assign_role, group_of
from .test_reviews import fresh, new_document

pytestmark = pytest.mark.django_db


@pytest.fixture
def laboratory(db):
    return PerformingLaboratory.objects.create(name="North laboratory", code="NORTH")


@pytest.fixture
def local(laboratory):
    return Team.objects.create(name="North team", slug="north", laboratory=laboratory)


@pytest.fixture
def document(module_on, lead, local):
    return services.create_document(
        actor=lead,
        number="DOC-N",
        title="North example",
        doc_type="procedure",
        owner_team=local,
        laboratory=local.laboratory,
    )


@pytest.fixture
def today():
    return services.laboratory_today()


def move(admin, team, laboratory):
    return update_team(
        actor=admin,
        team_id=team.pk,
        expected_revision=fresh(team).revision,
        reason="Changed coverage.",
        laboratory=laboratory,
    )


def test_named_and_team_targets_in_form_lookup_and_service(
    client, lead, document, local, team, tech, agent, portal, module_on
):
    add_member(actor=lead, team=local, user=tech)
    add_member(actor=lead, team=team, user=agent)
    url = reverse("documents:reading-assign", args=[document.pk])
    lookup = reverse("lookup", args=["role-holders"], query={"reading_for": document.pk})
    client.force_login(lead)
    page = client.get(url)
    form = page.context["form"]
    assert list(form.fields["team"].queryset) == [local]
    assert list(form.fields["person"].queryset) == [tech]
    assert lookup in page.content.decode()
    assert [row["value"] for row in client.get(lookup).json()["results"]] == [str(tech.pk)]
    for field, target in (("team", team), ("person", agent)):
        response = client.post(url, {field: target.pk, "expected_revision": document.revision})
        assert field in response.context["form"].errors
        with pytest.raises(ValidationError) as refusal:
            assign(lead, document, **{field: target})
        assert field in refusal.value.message_dict
    assert not ReadingAssignment.objects.exists()
    assign(lead, document, person=tech)
    assign(lead, document, team=local)
    assert reading.assigned_people(document) == {tech.pk}
    for user in (agent, portal):
        client.force_login(user)
        assert client.get(lookup).status_code == 403
    client.force_login(lead)
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    assert client.get(lookup).status_code == 404


def test_role_assignment_tracks_both_changes_and_keeps_signed_history(
    lead, director, document, local, team, tech, agent, pdf, today, make_user
):
    outside = make_user("nonmember", "client_services")
    add_member(actor=lead, team=team, user=tech)
    add_member(actor=lead, team=local, user=agent)
    assign_role(lead, document, "technical")
    version = release(lead, director, document, pdf, "1", today - timedelta(days=2))
    next_version = release(lead, director, document, pdf, "2", today, today + timedelta(days=1))
    assert not ReadingRequest.objects.exists()

    # Getting a role before membership or after it should have the same effect.
    group_of("technical").user_set.add(agent, outside)
    assert asked_people(version) == {agent.pk}
    membership = add_member(actor=lead, team=local, user=tech)
    for issued in (version, next_version):
        assert asked_people(issued) == {agent.pk, tech.pk}
    assert reading.assigned_people(document) == {agent.pk, tech.pk}

    signed = ack(tech, document, version)
    facts = signoffs.signed(signed.sign_off)["record"]["document"]
    assert facts["laboratory_id"] == local.laboratory_id
    remove_member(actor=lead, membership=membership, reason="Change of duties.")
    assert status_of(tech, version, today) == reading.ACKNOWLEDGED_STATUS
    assert status_of(tech, next_version, today) == reading.NO_LONGER
    assert reading.assigned_people(document) == {agent.pk}
    add_member(actor=lead, team=local, user=tech)
    assert status_of(tech, next_version, today) == reading.LATER
    assert ReadingRequest.objects.filter(person=tech).count() == 2
    assert reading.acknowledgement_intact(fresh(signed))


def test_team_moves_do_not_transfer_assignments_to_other_laboratories(
    lead, admin, director, document, laboratory, local, team, tech, agent, pdf, today, client
):
    original = team.laboratory
    add_member(actor=lead, team=local, user=tech)
    add_member(actor=lead, team=team, user=tech)
    assign(lead, document, team=local)
    assign_role(lead, document, "client_services")
    version = release(lead, director, document, pdf, "1", today)
    assert asked_people(version) == {tech.pk}
    move(admin, team, laboratory)
    move(admin, local, original)
    # Membership of another local team does not keep the moved team's assignment active.
    assert status_of(tech, version, today) == reading.NO_LONGER
    assert not reading.to_read(tech, today).exists()
    add_member(actor=lead, team=local, user=agent)
    assert asked_people(version) == {tech.pk}
    client.force_login(lead)
    detail = client.get(reverse("documents:detail", args=[document.pk]))
    assert "outside this laboratory" in detail.content.decode()
    move(admin, local, laboratory)
    assert asked_people(version) == {tech.pk, agent.pk}
    assert reading.assigned_people(document) == {tech.pk, agent.pk}
    assert status_of(tech, version, today) == reading.WAITING


def test_named_person_returns_to_another_team_after_a_new_version(
    lead, director, document, local, team, tech, pdf, today, admin
):
    member = add_member(actor=lead, team=local, user=tech)
    assign(lead, document, person=tech)
    remove_member(actor=lead, membership=member, reason="Reassigned.")
    version = release(lead, director, document, pdf, "1", today)
    add_member(actor=lead, team=team, user=tech)
    assert not asked_people(version)
    move(admin, team, local.laboratory)
    assert asked_people(version) == {tech.pk}


def test_acknowledgement_signed_before_laboratory_selection_still_matches(
    module_on, lead, team, director, tech, pdf, today, monkeypatch
):
    document = new_document(lead, team)
    assign(lead, document, person=tech)
    version = release(lead, director, document, pdf, "1", today)
    original = services.document_facts

    def previous_facts(document):
        facts = original(document)
        del facts["laboratory_id"]
        return facts

    with monkeypatch.context() as old:
        old.setattr(services, "document_facts", previous_facts)
        signed = ack(tech, document, version)
    assert reading.acknowledgement_intact(fresh(signed))
    assert "laboratory_id" not in signoffs.signed(signed.sign_off)["record"]["document"]


def test_report_filters_current_membership_once_and_csv_matches(
    client, lead, director, document, local, team, tech, agent, pdf, today
):
    add_member(actor=lead, team=local, user=tech)
    more = Team.objects.create(name="Other north team", slug="more", laboratory=local.laboratory)
    add_member(actor=lead, team=more, user=tech)
    add_member(actor=lead, team=team, user=agent)
    # Whole-organization documents can also ask a person with no team.
    whole = new_document(lead, team)
    assign(lead, whole, team=team)
    assign(lead, whole, person=tech)
    assign(lead, whole, person=lead)
    version = release(lead, director, whole, pdf, "1", today)
    ack(tech, whole, version)
    assert asked_people(version) == {agent.pk, tech.pk, lead.pk}
    args = [whole.pk, version.pk]
    report = reverse("documents:version-reading", args=args)
    export = reverse("documents:version-reading-export", args=args)
    client.force_login(director)
    assert len(client.get(report).context["requests"]) == 3
    options = {"laboratory": local.laboratory_id}
    page = client.get(report, options)
    assert [row.person_id for row in page.context["requests"]] == [tech.pk]
    assert page.context["counts"][reading.ACKNOWLEDGED_STATUS] == 1
    assert page.context["counts"][reading.WAITING] == 0
    assert page.context["export_url"] == f"{export}?laboratory={local.laboratory_id}"
    response = client.get(page.context["export_url"])
    (row,) = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert row["Username"] == tech.username
    assert row["Reader laboratory filter"] == local.laboratory.name
    assert row["Performing laboratory"] == "Whole organization"
    bad = client.get(report, {"laboratory": "missing"})
    assert bad.context["filter_form"].errors
    assert not bad.context["requests"] and not bad.context["export_url"]
    assert client.get(export, {"laboratory": "missing"}).status_code == 400
    client.force_login(tech)
    assert client.get(export, options).status_code == 404


def test_to_read_filters_by_document_laboratory_and_limits_rows_to_reader(
    client, lead, director, document, local, team, tech, agent, pdf, today
):
    add_member(actor=lead, team=local, user=tech)
    add_member(actor=lead, team=local, user=agent)
    assign(lead, document, team=local)
    whole = new_document(lead, team)
    assign(lead, whole, person=tech)
    release(lead, director, document, pdf, "1", today)
    release(lead, director, whole, pdf, "1", today)
    client.force_login(tech)
    url = reverse("documents:to-read")
    for options, expected in [
        ({"sort": "laboratory"}, [document.pk, whole.pk]),
        ({"laboratory": local.laboratory_id}, [document.pk]),
        ({"laboratory": "organization"}, [whole.pk]),
        ({"laboratory": "no-such-lab"}, []),
    ]:
        page = client.get(url, options)
        assert [row.version.document_id for row in page.context["page_obj"]] == expected


@pytest.mark.django_db(transaction=True)
def test_named_assignment_rechecks_after_membership_removal(
    lead, document, local, tech, monkeypatch
):
    member = add_member(actor=lead, team=local, user=tech)

    checking = Event()
    lock = reading.share_lock

    def checked(model, pks, **kwargs):
        ids = list(pks)
        if model is type(member):
            checking.set()
        return lock(model, ids, **kwargs)

    monkeypatch.setattr(reading, "share_lock", checked)
    with ThreadPoolExecutor(1) as workers:
        with transaction.atomic():
            remove_member(actor=lead, membership=member, reason="Reassigned.")
            save = workers.submit(in_thread(lambda: assign(lead, document, person=tech)))
            assert checking.wait(timeout=10)
        with pytest.raises(ValidationError, match="performing laboratory"):
            save.result(timeout=15)
    assert not ReadingAssignment.objects.filter(document=document).exists()
