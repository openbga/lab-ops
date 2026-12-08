"""Cases next to the review's round 1 findings (read acknowledgement), with synthetic records:
who is assigned held before the document, a member added read again under a lock, one join read
at one moment, refused forms showing only what their reader may read, the database guards and the
assignment form's messages."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from threading import Event

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from documents import reading, services
from documents.models import ReadingAssignment, ReadingRequest
from teams.models import Team
from teams.services import add_member, update_team

from .test_concurrency import in_thread
from .test_flow import fresh, new_document
from .test_reading_requests import assign, release, remove
from .test_review_reading_round1_writers import wait_for_finish_or_block
from .test_review_reviews_round1_concurrent import backend_pid


def url(name, *args):
    return reverse(f"documents:{name}", args=args)


# ------------------------------------------------------------------------------ held targets


def paused(monkeypatch, name):
    """Make reading.<name> wait, after it has read and held, until released; returns
    (released Event, Queue of the pausing connection's pid)."""
    original = getattr(reading, name)
    resume, pid = Event(), Queue()

    def wrapper(target):
        result = original(target)
        pid.put(backend_pid())
        assert resume.wait(timeout=20)
        return result

    monkeypatch.setattr(reading, name, wrapper)
    return resume, pid


@pytest.mark.django_db(transaction=True)
def test_a_team_renamed_while_it_is_assigned_is_named_as_saved(
    module_on, lead, admin, team, monkeypatch
):
    document = new_document(lead, team)
    resume, pid = paused(monkeypatch, "_held_team")

    rename_pid = Queue()

    def rename():
        rename_pid.put(backend_pid())
        update_team(
            actor=admin,
            team_id=team.pk,
            expected_revision=fresh(team).revision,
            reason="New name.",
            name="Chemistry bench",
        )

    with ThreadPoolExecutor(2) as pool:
        try:
            assigning = pool.submit(in_thread(lambda: assign(lead, document, team=team)))
            writer = pid.get(timeout=10)
            renaming = pool.submit(in_thread(rename))
            wait_for_finish_or_block(renaming, rename_pid.get(timeout=10), writer)
            assert not renaming.done(), "The rename did not wait for the held team"
        finally:
            resume.set()
        assignment, _ = assigning.result(timeout=15)
        renaming.result(timeout=15)
    event = AuditEvent.objects.filter(action="document.reading_assigned").latest("pk")
    assert event.after["assignment"] == assignment.pk
    assert event.after["name"] == team.name  # as held when it was saved
    assert fresh(team).name == "Chemistry bench"


@pytest.mark.django_db(transaction=True)
def test_a_person_given_back_their_account_while_assigning_is_read_as_it_then_stands(
    module_on, lead, tech
):
    """The person is read under the hold, not from the form's earlier reading: an account
    deactivated when the form was drawn and active again by the save is assigned."""
    document = new_document(lead, team=Team.objects.create(slug="t-held", name="Held"))
    stale = fresh(tech)
    tech.is_active = False
    tech.save(update_fields=["is_active"])
    tech.is_active = True
    tech.save(update_fields=["is_active"])
    assignment, _ = assign(lead, document, person=stale)
    assert assignment.person_id == tech.pk


@pytest.mark.django_db
def test_an_account_deactivated_before_the_save_is_refused_whatever_the_form_read(
    module_on, lead, tech
):
    document = new_document(lead, team=Team.objects.create(slug="t-held2", name="Held 2"))
    stale = fresh(tech)
    tech.is_active = False
    tech.save(update_fields=["is_active"])
    with pytest.raises(ValidationError) as refusal:
        assign(lead, document, person=stale)
    assert refusal.value.message_dict == {"person": ["Choose an active staff account."]}
    assert not ReadingAssignment.objects.exists()


@pytest.mark.django_db
def test_a_team_deactivated_before_the_save_is_refused_whatever_the_form_read(
    module_on, lead, admin, team
):
    document = new_document(lead, team)
    other = Team.objects.create(slug="t-closing", name="Closing")
    stale = fresh(other)
    update_team(
        actor=admin,
        team_id=other.pk,
        expected_revision=other.revision,
        reason="Closed.",
        is_active=False,
    )
    with pytest.raises(ValidationError) as refusal:
        assign(lead, document, team=stale)
    assert refusal.value.message_dict == {"team": ["Choose an active team."]}


# ------------------------------------------------------------------------------ a member added


@pytest.mark.django_db
@pytest.mark.parametrize("change", ["deactivated", "role-removed"])
def test_a_member_read_again_under_the_lock_is_refused_when_no_longer_staff(
    module_on, lead, director, team, tech, pdf, change
):
    """add_member decides from the account read under its lock, not from the instance the form
    passed: nothing is written, neither the membership nor a reading request."""
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    other = Team.objects.create(slug="t-join", name="Join")
    assign(lead, document, team=other)
    stale = fresh(tech)
    if change == "deactivated":
        tech.is_active = False
        tech.save(update_fields=["is_active"])
    else:
        tech.groups.clear()
    with pytest.raises(ValidationError):
        add_member(actor=lead, team=other, user=stale)
    assert not other.memberships.exists()
    assert not ReadingRequest.objects.filter(version=version, person=tech).exists()


@pytest.mark.django_db
def test_a_member_given_a_role_after_the_form_read_them_is_added_and_asked(
    module_on, lead, director, team, no_role, pdf
):
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    other = Team.objects.create(slug="t-join2", name="Join 2")
    assign(lead, document, team=other)
    stale = fresh(no_role)
    no_role.groups.add(Group.objects.get_or_create(name="technical")[0])
    add_member(actor=lead, team=other, user=stale)
    assert ReadingRequest.objects.filter(version=version, person=no_role).exists()


# ------------------------------------------------------------------------------ one join


@pytest.mark.django_db(transaction=True)
def test_a_join_while_an_assignment_is_being_removed_shows_the_request_as_no_longer_assigned(
    module_on, lead, director, team, tech, pdf
):
    """Documented (round 2 resolution): a join reads each assigned document without holding it,
    so a removal not yet committed is read as still assigned; the request it writes then shows as
    No longer assigned and is left off the member's To read list."""
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    other = Team.objects.create(slug="t-race", name="Race")
    assignment, _ = assign(lead, document, team=other)
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            remove(lead, document, assignment)
            pool.submit(in_thread(lambda: add_member(actor=lead, team=other, user=tech))).result(
                timeout=20
            )
    assert other.memberships.filter(user=tech).exists()
    today = services.laboratory_today()
    assert (
        reading.request_status(
            reading.with_standing(ReadingRequest.objects.filter(version=version, person=tech))
            .select_related("version")
            .get(),
            today,
        )
        == reading.NO_LONGER
    )
    assert not reading.to_read(fresh(tech), today).exists()


# ------------------------------------------------------------------------------ refused forms


def _technical_from_now_on(monkeypatch, person):
    from documents import views

    read_account = views.reading_account
    technical, _ = Group.objects.get_or_create(name="technical")

    def technical_snapshot(request):
        person.groups.set([technical])
        return read_account(request)

    monkeypatch.setattr(views, "reading_account", technical_snapshot)


@pytest.mark.django_db
@pytest.mark.parametrize("route_name", ["reading-assign", "reading-remove"])
def test_a_refused_form_still_names_them_for_an_approver_of_the_type(
    client, make_user, module_on, lead, team, route_name, monkeypatch
):
    """The reader who loses the supervisor role but approves the document's type still sees the
    Reading panel, so the refused form still names who it is assigned to."""
    from documents.tests.conftest import grant

    document = new_document(lead, team)
    witness = make_user("witness", "technical", first_name="Roster", last_name="Example")
    assignment, _ = assign(lead, document, person=witness)
    grant(lead, "approve_procedures")
    path = (
        url(route_name, document.pk)
        if route_name == "reading-assign"
        else url(route_name, document.pk, assignment.pk)
    )
    client.force_login(lead)
    original = client.get(path)
    _technical_from_now_on(monkeypatch, lead)
    revision = original.context["form"]["expected_revision"].value()
    response = client.post(path, {"expected_revision": revision})
    assert b"Roster Example" in response.content
    assert b"Supervisors manage controlled documents." in response.content


@pytest.mark.django_db
def test_a_refused_acknowledgement_keeps_the_facts_for_a_reader_of_every_version(
    client, module_on, lead, director, team, pdf, monkeypatch
):
    """A supervisor asked to read a version reads every version, so the facts stay on the form
    drawn again after the version stopped being in effect."""
    today = services.laboratory_today()
    tomorrow = today + timedelta(days=1)
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", today)
    assign(lead, document, person=lead)
    services.retire_document(
        actor=lead,
        document=document,
        retired_on=tomorrow,
        reason="End of use.",
        expected_revision=fresh(document).revision,
    )
    path = url("acknowledge", document.pk, version.pk)
    client.force_login(lead)
    original = client.get(path)
    one_day = services.one_day
    monkeypatch.setattr(
        services, "one_day", lambda day=None: one_day(tomorrow if day is None else day)
    )
    digest = original.context["form"]["shown_digest"].value()
    response = client.post(path, {"shown_digest": digest})
    assert reading.LAPSED.encode() in response.content
    assert version.sha256.encode() in response.content


@pytest.mark.django_db
def test_an_ordinary_reader_never_sees_a_scheduled_versions_file_on_the_form(
    client, module_on, lead, director, team, tech, pdf
):
    """A request asked from a later day: the form is not drawn (it returns to the document with
    the reason), so the scheduled version's file is never shown to the reader."""
    today = services.laboratory_today()
    document = new_document(lead, team)
    release(lead, director, document, pdf, "1", today - timedelta(days=3))
    assign(lead, document, person=tech)
    later = release(lead, director, document, pdf, "2", today, effective=today + timedelta(days=2))
    response = client.get(url("acknowledge", document.pk, later.pk), HTTP_HOST="testserver")
    assert response.status_code == 302  # anonymous: sign in first
    client.force_login(tech)
    response = client.get(url("acknowledge", document.pk, later.pk))
    assert response.status_code == 302
    assert response.url == url("detail", document.pk)
    assert later.sha256.encode() not in client.get(response.url).content


# ------------------------------------------------------------------------------ database guards


@pytest.mark.django_db
def test_the_id_of_an_open_request_or_an_assignment_in_force_is_not_changed(
    module_on, lead, director, team, tech, pdf
):
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    assignment, _ = assign(lead, document, person=tech)
    request = ReadingRequest.objects.get(version=version, person=tech)
    for table, pk in (
        ("documents_readingrequest", request.pk),
        ("documents_readingassignment", assignment.pk),
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"UPDATE {table} SET id = id + 1000 WHERE id = %s", [pk])


@pytest.mark.django_db
@pytest.mark.parametrize("reason", ["\t", "\n\n", " \r\n "])
def test_a_removal_reason_of_only_white_space_is_refused_by_the_database(
    module_on, lead, team, tech, reason
):
    document = new_document(lead, team)
    assignment, _ = assign(lead, document, person=tech)
    with pytest.raises(DatabaseError), transaction.atomic():
        ReadingAssignment.objects.filter(pk=assignment.pk).update(
            removed_at=timezone.now(), removed_by=lead, removal_reason=reason
        )


@pytest.mark.django_db
def test_a_removal_reason_with_text_after_spaces_is_accepted(module_on, lead, team, tech):
    document = new_document(lead, team)
    assignment, _ = assign(lead, document, person=tech)
    ReadingAssignment.objects.filter(pk=assignment.pk).update(
        removed_at=timezone.now(), removed_by=lead, removal_reason="  Left the bench."
    )
    assert fresh(assignment).removal_reason == "  Left the bench."


# ------------------------------------------------------------------------------ form messages


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "message"),
    [("team", "Choose an active team."), ("person", "Choose an active staff account.")],
)
def test_an_unknown_or_ineligible_choice_says_which_kind_is_needed(
    client, module_on, lead, team, portal, field, message
):
    document = new_document(lead, team)
    client.force_login(lead)
    value = 999_999 if field == "team" else portal.pk
    response = client.post(
        url("reading-assign", document.pk),
        {field: value, "expected_revision": fresh(document).revision},
    )
    assert response.status_code == 200
    assert response.context["form"].errors[field] == [message]
    assert not ReadingAssignment.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("route_name", ["edit", "version-add", "review-period", "reading-assign"])
def test_document_forms_name_the_section_and_its_documents_tab(
    client, module_on, lead, team, route_name
):
    document = new_document(lead, team)
    client.force_login(lead)
    response = client.get(url(route_name, document.pk))
    crumbs = response.context["crumbs"]
    assert crumbs[0] == ("Controlled documents", None)
    assert crumbs[1] == ("Documents", url("list"))


# ------------------------------------------------------------------------------ round 3


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("targets", ["both", "neither"])
def test_a_call_naming_both_targets_or_neither_is_refused_without_waiting_for_the_targets(
    module_on, lead, team, tech, targets
):
    """Refused before the targets, the document or the audience are held: a team held FOR UPDATE
    (a member being added) and the person's account held by another change make it wait for
    neither. The acting account and the module's switch are held first, as in every change."""
    from accounts.models import User

    document = new_document(lead, team)
    kwargs = {"team": team, "person": tech} if targets == "both" else {}
    with ThreadPoolExecutor(1) as pool, transaction.atomic():
        Team.objects.select_for_update().get(pk=team.pk)
        User.objects.select_for_update(no_key=True).get(pk=tech.pk)
        attempt = pool.submit(in_thread(lambda: assign(lead, document, **kwargs)))
        with pytest.raises(ValidationError) as refusal:
            attempt.result(timeout=5)
    expected = reading.ASSIGN_ONE if targets == "both" else reading.ASSIGN_NONE
    assert refusal.value.messages == [expected]
    assert not ReadingAssignment.objects.exists()
