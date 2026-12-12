"""Ordinary concurrent document, desk and membership changes on separate PostgreSQL connections."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from functools import partial
from queue import Queue
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction

from accounts import deactivation
from core import modules
from core.models import AuditEvent
from desk import services as desk
from desk.tests.conftest import category as category
from desk.tests.conftest import group as group
from desk.tests.test_contract import new_request
from documents import reading, services
from documents.models import ReadingRequest
from teams import services as teams
from teams.models import Team, TeamMembership

from .test_concurrency import in_thread
from .test_flow import fresh, new_document
from .test_reading_requests import ack, assign, release, remove
from .test_review_reading_round1_writers import wait_for_finish_or_block
from .test_review_reviews_round1_concurrent import backend_pid

pytestmark = pytest.mark.django_db(transaction=True)

JOIN_LIMIT = (
    "Documented limit (round 2 resolution): adding a team member reads each assigned document in "
    "turn without holding it (documents.reading.ask_team_member; docs/architecture.md, "
    "docs/product.md Known limits); holding them deadlocked with document edits (round 2 "
    "finding 1)."
)


@contextmanager
def overlapping(operation):
    """Start the other service at the chosen boundary. It can finish or wait on this connection."""
    pids = Queue()
    future = None

    def run():
        pids.put(backend_pid())
        return operation()

    with ThreadPoolExecutor(max_workers=1) as pool:

        def start():
            nonlocal future
            assert future is None
            future = pool.submit(in_thread(run))
            wait_for_finish_or_block(future, pids.get(timeout=10), backend_pid())
            return future

        yield start
        assert future is not None
        future.result(timeout=15)


def test_moving_document_ownership_and_joining_its_reading_team_both_commit(
    module_on, lead, director, team, tech, pdf
):
    target = Team.objects.create(slug="receiving", name="Receiving")
    doc = new_document(lead, team)
    version = release(lead, director, doc, pdf, "1", services.laboratory_today())
    assign(lead, doc, team=target)
    join = partial(teams.add_member, actor=lead, team=target, user=tech)

    with overlapping(join) as start_join:
        with transaction.atomic():
            services.edit_document(
                actor=lead,
                document=doc,
                title=doc.title,
                owner_team=target,
                expected_revision=fresh(doc).revision,
                reason="Correct the details of the synthetic document.",
            )
            start_join()
    assert fresh(doc).owner_team_id == target.pk
    assert ReadingRequest.objects.filter(version=version, person=tech).count() == 1


def test_assigning_a_ticket_while_an_existing_team_member_is_added_again(
    module_on, lead, admin, team, category, tech, director, pdf
):
    doc = new_document(lead, team)
    version = release(lead, director, doc, pdf, "1", services.laboratory_today())
    assign(lead, doc, team=team)
    teams.add_member(actor=lead, team=team, user=tech)
    ticket = new_request(lead, category, team=team)

    def duplicate_join():
        with pytest.raises(ValidationError, match="already belongs"):
            teams.add_member(actor=admin, team=team, user=tech)

    locked_team = desk._current_team
    with overlapping(duplicate_join) as start_join:

        def finish_assignment(target):
            start_join()
            return locked_team(target)

        with patch.object(desk, "_current_team", finish_assignment):
            desk.assign(
                actor=lead,
                request=ticket,
                expected_revision=ticket.revision,
                team=team,
                assignee=tech,
            )
    assert fresh(ticket).assignee_id == tech.pk
    assert ReadingRequest.objects.filter(version=version, person=tech).count() == 1


@pytest.mark.xfail(strict=True, reason=JOIN_LIMIT)
def test_join_assesses_no_new_reading_for_two_documents_at_one_moment(
    module_on, lead, director, team, tech, pdf
):
    today = services.laboratory_today()
    documents = [new_document(lead, team, number) for number in ("SOP-A", "SOP-B")]
    current, successor = [], []
    for doc in documents:
        current.append(release(lead, director, doc, pdf, "1", today))
        named, _ = assign(lead, doc, person=tech)
        remove(lead, doc, named)
        assign(lead, doc, team=team)
        successor.append(
            release(
                lead,
                director,
                doc,
                pdf,
                "2",
                today,
                effective=today + timedelta(days=1),
                needs_reading=False,
            )
        )

    # Both old requests can still be signed. If the signatures commit in A, B order,
    # one reading of those signatures can ask for both successors, only B, or neither.
    def sign_both():
        for doc, version in zip(documents, current, strict=True):
            ack(tech, doc, version)

    ask = reading._ask_assigned
    with overlapping(sign_both) as start_signing:

        def ask_one(actor, document, people, because, day):
            requests = ask(actor, document, people, because, day)
            if document.pk == documents[0].pk:
                start_signing()
            return requests

        with patch.object(reading, "_ask_assigned", ask_one):
            teams.add_member(actor=lead, team=team, user=tech)

    asked = set(
        ReadingRequest.objects.filter(person=tech, version__in=successor).values_list(
            "version__document__number", flat=True
        )
    )
    assert asked in ({"SOP-A", "SOP-B"}, {"SOP-B"}, set()), f"Successors requested: {sorted(asked)}"


def test_two_joins_to_different_teams_write_one_request_and_one_ask_event(
    module_on, lead, director, team, tech, pdf
):
    other = Team.objects.create(slug="other", name="Other")
    doc = new_document(lead, team)
    version = release(lead, director, doc, pdf, "1", services.laboratory_today())
    for target in (team, other):
        assign(lead, doc, team=target)
    with overlapping(partial(teams.add_member, actor=lead, team=other, user=tech)) as second:
        with transaction.atomic():
            teams.add_member(actor=lead, team=team, user=tech)
            second()
    assert TeamMembership.objects.filter(user=tech).count() == 2
    assert ReadingRequest.objects.filter(version=version, person=tech).count() == 1
    assert AuditEvent.objects.filter(action="document.reading_asked").count() == 1


def test_join_survives_switch_off_but_a_new_assignment_observes_it(
    module_on, lead, admin, tech, director, team, agent, pdf
):
    doc = new_document(lead, team)
    version = release(lead, director, doc, pdf, "1", services.laboratory_today())
    assign(lead, doc, team=team)

    def assign_after_switch():
        with pytest.raises(modules.ModuleOff):
            assign(lead, doc, person=agent)

    join = partial(teams.add_member, actor=lead, team=team, user=tech)
    with overlapping(assign_after_switch) as start_assign, overlapping(join) as start_join:
        with transaction.atomic():
            modules.set_enabled(
                actor=admin,
                key="documents",
                enabled=False,
                expected_revision=module_on.revision,
                reason="Pause the module.",
            )
            start_assign()
            assert start_join().done()
    assert list(
        ReadingRequest.objects.filter(version=version).values_list("person_id", flat=True)
    ) == [tech.pk]


def test_account_deactivation_rechecks_holdings_after_the_join_and_releases_open_tickets(
    module_on, lead, make_user, tech, team, category, director, pdf
):
    owner = make_user("account-owner", "admin", is_staff=True, is_superuser=True)
    old_team = Team.objects.create(slug="old-team", name="Old team")
    teams.add_member(actor=lead, team=old_team, user=tech)
    ticket = new_request(lead, category, team=old_team, assignee=tech)
    doc = new_document(lead, team)
    version = release(lead, director, doc, pdf, "1", services.laboratory_today())
    assign(lead, doc, team=team)
    before = deactivation.fingerprint(deactivation.holdings(tech.pk))

    def deactivate(drawn):
        return deactivation.deactivate(
            actor=owner, account_id=tech.pk, reason="End of training.", drawn=drawn
        )

    def try_old_form():
        with pytest.raises(ValidationError, match="What this account holds changed"):
            deactivate(before)

    with overlapping(try_old_form) as try_deactivation:
        with transaction.atomic():
            teams.add_member(actor=lead, team=team, user=tech)
            try_deactivation()
    assert fresh(tech).is_active and fresh(ticket).assignee_id == tech.pk
    deactivate(deactivation.fingerprint(deactivation.holdings(tech.pk)))
    assert not fresh(tech).is_active and fresh(ticket).assignee_id is None
    assert ReadingRequest.objects.filter(version=version, person=tech).count() == 1
    assert not reading.to_read(fresh(tech), services.laboratory_today()).exists()


def test_account_administration_waits_for_the_supervisors_membership_change_to_commit(
    module_on, lead, make_user, team, tech, director, pdf
):
    from accounts.tests.test_confirm_identity import account_change
    from documents.tests.conftest import PASSWORD
    from documents.tests.test_reviews_round1_resolution import browser

    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    assign(lead, document, team=team)
    owner = make_user("account-owner", "admin", is_staff=True, is_superuser=True)
    technical = tech.groups.get(name="technical")

    def change_manager_role():
        response = account_change(
            browser(owner), lead, groups=[technical.pk], confirm_password=PASSWORD
        )
        assert response.status_code == 302
        assert list(fresh(lead).groups.values_list("name", flat=True)) == ["technical"]
        return TeamMembership.objects.filter(team=team, user=tech).exists()

    # The membership and reading request have been written by a supervisor, but haven't
    # committed. Observe whether the normal account form waits for that actor's decision.
    with overlapping(change_manager_role) as change_role:
        with transaction.atomic():
            teams.add_member(actor=lead, team=team, user=tech)
            assert ReadingRequest.objects.filter(version=version, person=tech).exists()
            observed = change_role()
    assert observed.result(), "The actor's role change committed before the membership was visible."


def test_removing_one_membership_releases_its_ticket_while_the_person_joins_another_team(
    module_on, lead, team, tech, category, director, pdf
):
    other = Team.objects.create(slug="new-team", name="New team")
    membership = teams.add_member(actor=lead, team=team, user=tech)
    ticket = new_request(lead, category, team=team, assignee=tech)
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    assign(lead, document, team=other)
    removal = partial(
        teams.remove_member, actor=lead, membership=membership, reason="Rotation ended."
    )
    with overlapping(removal) as start_removal:
        with transaction.atomic():
            teams.add_member(actor=lead, team=other, user=tech)
            ended = start_removal()
    assert ended.result() == 1
    assert fresh(ticket).assignee_id is None
    assert set(TeamMembership.objects.filter(user=tech).values_list("team_id", flat=True)) == {
        other.pk
    }
    assert ReadingRequest.objects.filter(version=version, person=tech).count() == 1
