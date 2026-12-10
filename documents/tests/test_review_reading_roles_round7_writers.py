"""Account edits and setup grants alongside ticket, team and document writes on PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial

import pytest
from django.contrib.auth.models import Group
from django.db import transaction

from accounts.models import User
from accounts.setup import setup_lab
from accounts.tests.test_admin import add_user
from core.models import AuditEvent
from desk import services as desk
from desk.tests.test_contract import new_request
from documents import services
from documents.models import ReadingRequest
from taxonomy.models import RequestCategory
from teams.models import TeamMembership
from teams.services import add_member

from .test_concurrency import fresh, in_thread
from .test_reading_requests import ack, assign
from .test_reading_roles import asked_events, assign_role, group_of
from .test_review_reading_roles_round1_transactions import browser, drawn_page, one_asked
from .test_review_reading_roles_round2_signals import effective as effective
from .test_review_reading_roles_round6_renames import submit_until_waiting
from .test_reviews import approve, schedule, submit, upload

pytestmark = pytest.mark.django_db(transaction=True)


def overlap(grant, operation, grant_first, waits):
    """Observe a one-way database wait, or that the second operation commits before the first."""
    first, second = (grant, operation) if grant_first else (operation, grant)
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            first()
            if waits:
                pending = submit_until_waiting(pool, second)
            else:
                pending = pool.submit(in_thread(second))
                pending.result(timeout=20)
        pending.result(timeout=20)


@pytest.fixture(params=["account page", "setup"])
def grant(request, make_user):
    editor = make_user("groups-editor", is_superuser=True, is_staff=True)
    setup_lab(username=editor.username, lab_name="Review laboratory")
    retained = Group.objects.create(name="Weekday rotation")
    reader = make_user("rotation-reader", "technical", retained.name)
    new_role = group_of("account_manager")
    before = {retained.name, "technical"}
    after = before | {new_role.name}
    if request.param == "account page":
        extra = Group.objects.create(name="Holiday rotation")
        after.add(extra.name)
        page = drawn_page(
            editor, reader, groups=[extra.pk, new_role.pk, retained.pk, group_of("technical").pk]
        )
        action, actor = "account.updated", editor

        def save():
            assert page().status_code == 302
    else:
        action, actor = "setup.account_roles_added", reader

        def save():
            assert setup_lab(username=reader.username, roles=[new_role.name]).changed

    def save_and_check():
        save()
        event = AuditEvent.objects.get(action=action, object_id=str(reader.pk))
        assert event.actor == actor
        assert set(event.before["groups"]) == before
        assert set(event.after["groups"]) == after
        assert set(reader.groups.values_list("name", flat=True)) == after

    return reader, save_and_check, request.param


@pytest.mark.parametrize("grant_first", [True, False], ids=["grant-first", "ticket-first"])
@pytest.mark.parametrize("same", [True, False], ids=["same-assignee", "other-assignee"])
def test_account_grant_and_ticket_assignment_with_shared_group_names(
    grant, effective, lead, team, make_user, grant_first, same
):
    reader, save, path = grant
    doc, version = effective
    assignee = reader if same else make_user("other-assignee", "technical", "account_manager")
    assign_role(lead, doc, "account_manager")
    TeamMembership.objects.create(team=team, user=assignee)
    parent = RequestCategory.objects.create(key="group-desk", name="Desk")
    category = RequestCategory.objects.create(key="group-desk-intake", name="Intake", parent=parent)
    ticket = new_request(lead, category)
    give_ticket = partial(
        desk.assign,
        actor=lead,
        request=ticket,
        expected_revision=ticket.revision,
        team=team,
        assignee=assignee,
    )
    # A change-page save updates the reader's account. Setup adds memberships without changing
    # that row. The ticket reads the assignee's existing group names FOR KEY SHARE.
    overlap(save, give_ticket, grant_first, waits=same and path == "account page")
    assert fresh(ticket).assignee_id == assignee.pk
    assert (
        AuditEvent.objects.filter(action="request.assigned", object_id=str(ticket.pk)).count() == 1
    )
    one_asked(reader, version)


@pytest.mark.parametrize("grant_first", [True, False], ids=["grant-first", "reading-first"])
@pytest.mark.parametrize("operation", ["team join", "named assignment", "future effective date"])
def test_account_grant_and_document_audience_writers_agree_on_the_recipient(
    grant, effective, lead, director, team, pdf, grant_first, operation
):
    reader, save, _ = grant
    doc, version = effective
    assign_role(lead, doc, "account_manager")
    if operation == "team join":
        assign(lead, doc, team=team)
        change = partial(add_member, actor=lead, team=team, user=reader)
    elif operation == "named assignment":
        change = partial(assign, lead, doc, person=reader)
    else:
        later = upload(lead, doc, pdf, label="2")
        submit(lead, doc, later)
        approve(director, doc, later)
        due = services.laboratory_today() + timedelta(days=2)
        change = partial(schedule, lead, doc, later, due)

    overlap(save, change, grant_first, waits=True)
    one_asked(reader, version)
    events = {event.after["version"]: event.after for event in asked_events(doc)}
    assert all(event["people"] == [reader.pk] for event in events.values())
    if operation == "team join":
        assert TeamMembership.objects.filter(team=team, user=reader).exists()
        assert events[version.pk]["because"] == ("role" if grant_first else "team")
    elif operation == "named assignment":
        assert doc.reading_assignments.filter(person=reader, removed_at=None).exists()
        assert events[version.pk]["because"] == ("role" if grant_first else "assigned")
    else:
        one_asked(reader, later)
        assert ReadingRequest.objects.get(person=reader, version=later).asked_on == due
        assert events[later.pk]["because"] == ("effective" if grant_first else "role")


@pytest.mark.parametrize("grant_first", [True, False], ids=["grant-first", "sign-first"])
def test_account_grant_and_own_acknowledgement_sign_the_roles_held_at_the_time(
    grant, effective, lead, grant_first
):
    reader, save, _ = grant
    doc, version = effective
    assign(lead, doc, person=reader)
    assign_role(lead, doc, "account_manager")
    overlap(save, partial(ack, reader, doc, version), grant_first, waits=True)
    one_asked(reader, version)
    row = ReadingRequest.objects.get(person=reader, version=version)
    assert row.sign_off.signed_by_id == reader.pk
    roles = set(row.sign_off.signer_roles.split(", "))
    assert roles == ({"Technical staff", "Account manager"} if grant_first else {"Technical staff"})


@pytest.mark.parametrize("new_first", [True, False], ids=["account-first", "schedule-first"])
def test_new_account_with_role_and_custom_group_and_a_scheduled_version(
    make_user, effective, lead, director, pdf, new_first
):
    doc, first = effective
    manager = make_user("new-accounts-editor", is_staff=True, is_superuser=True)
    client = browser(manager)
    custom = Group.objects.create(name="Intake shift")
    role = group_of("account_manager")
    assign_role(lead, doc, role.name)
    pending = upload(lead, doc, pdf, label="2")
    submit(lead, doc, pending)
    approve(director, doc, pending)
    due = services.laboratory_today() + timedelta(days=1)
    username = "new-on-intake"

    def create():
        result = add_user(
            client,
            username=username,
            email="new-intake@example.invalid",
            groups=[role.pk, custom.pk],
        )
        assert result.status_code == 302

    overlap(create, partial(schedule, lead, doc, pending, due), new_first, waits=True)
    reader = User.objects.get(username=username)
    created = AuditEvent.objects.get(action="account.created", object_id=str(reader.pk))
    assert set(created.after["groups"]) == {role.name, custom.name}
    assert created.actor == manager
    one_asked(reader, first)
    one_asked(reader, pending)
    assert ReadingRequest.objects.get(person=reader, version=pending).asked_on == due
