"""Role-based reading alongside independent account and laboratory work. Synthetic records only."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import Client
from django.urls import reverse

from accounts import session_list
from accounts.acting import ACCESS_GATE, INT4
from accounts.admin import CHANGED_SINCE_DRAWN
from accounts.models import AccountSession, User
from accounts.setup import setup_lab
from accounts.tests.test_confirm_identity import page_data
from core.models import AuditEvent, Lab
from desk import services as desk
from desk.tests.test_contract import new_request
from documents import reading, services
from documents.models import ReadingRequest
from taxonomy.models import RequestCategory
from teams import services as teams
from teams.models import TeamMembership

from .conftest import PASSWORD
from .test_concurrency import fresh, in_thread
from .test_reading_requests import ack, assign, release
from .test_reading_roles import assign_role

pytestmark = pytest.mark.django_db(transaction=True)


def together(first, second):
    """Start independent operations on separate connections and propagate either worker's error."""
    start_line = threading.Barrier(2)

    def run(work):
        start_line.wait(timeout=10)
        return work()

    with ThreadPoolExecutor(2) as pool:
        replies = [pool.submit(in_thread(lambda work=work: run(work))) for work in (first, second)]
        return [reply.result(timeout=30) for reply in replies]


@pytest.fixture
def owner(make_user):
    return make_user("grant-owner", is_superuser=True, is_staff=True)


@pytest.fixture
def document(module_on, lead, team):
    return services.create_document(
        actor=lead,
        number="SOP-REVIEW-01",
        title="Synthetic reading procedure",
        doc_type="procedure",
        owner_team=team,
    )


@pytest.fixture
def v1(document, lead, director, pdf):
    return release(lead, director, document, pdf, "1", services.laboratory_today())


@pytest.fixture
def person(make_user):
    return make_user("grant-recipient", "technical")


def browser(user):
    http = Client()
    http.force_login(user)
    return http


def drawn_page(owner, person, **changes):
    http = browser(owner)
    url = reverse("admin:accounts_user_change", args=[person.pk])
    opened = http.get(url)
    assert opened.status_code == 200
    values = page_data(opened.context["adminform"].form, **changes)
    return lambda: http.post(url, values)


@pytest.fixture
def grant_page(owner, person, document, v1, lead):
    assign_role(lead, document, "supervisor")
    ids = list(
        Group.objects.filter(name__in=["supervisor", "technical"]).values_list("pk", flat=True)
    )
    return drawn_page(owner, person, groups=ids)


def one_asked(person, version):
    assert ReadingRequest.objects.filter(version=version, person=person).count() == 1
    assert (
        AuditEvent.objects.filter(
            action="document.reading_asked",
            object_id=str(version.document_id),
            after__version=version.pk,
            after__people__contains=[person.pk],
        ).count()
        == 1
    )


def granted(response, person, version):
    assert response.status_code == 302
    assert person.groups.filter(name="supervisor").exists()
    one_asked(person, version)


@pytest.mark.parametrize("joining", [True, False], ids=["add", "remove"])
def test_account_role_grant_and_team_membership_change(
    grant_page, person, team, lead, document, v1, joining
):
    assign(lead, document, team=team)
    if joining:

        def change_membership():
            return teams.add_member(actor=lead, team=team, user=person)
    else:
        member = teams.add_member(actor=lead, team=team, user=person)

        def change_membership():
            return teams.remove_member(actor=lead, membership=member, reason="Shift change")

    saved, _ = together(grant_page, change_membership)
    granted(saved, person, v1)
    assert TeamMembership.objects.filter(team=team, user=person).exists() == joining


def test_ticket_assignment_and_account_role_grant(grant_page, lead, person, team, v1):
    TeamMembership.objects.create(team=team, user=person)
    group = RequestCategory.objects.create(key="synthetic", name="Synthetic")
    category = RequestCategory.objects.create(
        key="synthetic-query", name="Synthetic query", parent=group
    )
    ticket = new_request(lead, category)

    def give_ticket():
        return desk.assign(
            actor=lead,
            request=ticket,
            expected_revision=ticket.revision,
            team=team,
            assignee=person,
        )

    saved, _ = together(grant_page, give_ticket)
    granted(saved, person, v1)
    assert fresh(ticket).assignee_id == person.pk


def test_group_page_and_account_role_grant(grant_page, owner, person, v1):
    # A second browser opens the role group whose new member the other page saves.
    second_browser = browser(owner)
    group = Group.objects.get(name="supervisor")
    capability = Permission.objects.get(codename="approve_procedures")
    url = reverse("admin:auth_group_change", args=[group.pk])
    data = page_data(second_browser.get(url).context["adminform"].form, permissions=[capability.pk])
    saved, group_saved = together(grant_page, lambda: second_browser.post(url, data))
    granted(saved, person, v1)
    assert group_saved.status_code == 302
    assert group.permissions.filter(pk=capability.pk).exists()


def test_setup_and_account_page_keep_both_grants_or_report_a_stale_page(
    grant_page, owner, person, document, v1, lead
):
    Lab.objects.get_or_create(pk=1, defaults={"name": "Synthetic laboratory"})
    assign_role(lead, document, "client_services")
    saved, setup_result = together(
        grant_page, lambda: setup_lab(username=person.username, roles=["client_services"])
    )
    assert setup_result.changed
    assert person.groups.filter(name="client_services").exists()
    if saved.status_code == 200:
        assert CHANGED_SINCE_DRAWN in saved.context["adminform"].form.non_field_errors()
        assert not person.groups.filter(name="supervisor").exists()
        all_groups = Group.objects.filter(name__in=["client_services", "technical", "supervisor"])
        saved = drawn_page(owner, person, groups=list(all_groups.values_list("pk", flat=True)))()
    granted(saved, person, v1)
    assert set(person.groups.values_list("name", flat=True)) == {
        "technical",
        "supervisor",
        "client_services",
    }


def test_sign_in_while_a_role_is_granted(grant_page, person, v1):
    second_browser = Client()
    saved, signed_in = together(
        grant_page,
        lambda: second_browser.post(
            reverse("account_login"), {"login": person.username, "password": PASSWORD}
        ),
    )
    granted(saved, person, v1)
    assert signed_in.status_code == 302
    assert AccountSession.objects.filter(
        user=person, ended_at__isnull=True, factor="password"
    ).exists()


def test_password_change_while_a_role_is_granted(grant_page, person, v1):
    new_password = "synthetic-password-for-this-test"

    def change_password():
        current = fresh(person)
        current.set_password(new_password)
        current.save(update_fields=["password"])

    saved, _ = together(grant_page, change_password)
    granted(saved, person, v1)
    assert fresh(person).check_password(new_password)


def test_session_ending_while_a_role_is_granted(grant_page, owner, person, v1):
    browser(person)
    session = AccountSession.objects.get(user=person, ended_at__isnull=True)
    saved, ended = together(
        grant_page,
        lambda: session_list.end_account_sessions(
            actor=owner, account_id=person.pk, reason="Synthetic session end."
        ),
    )
    granted(saved, person, v1)
    assert ended == [str(session.pk)]
    assert fresh(session).ending == AccountSession.Ending.ADMINISTRATOR


@pytest.mark.parametrize("change", ["deactivate", "remove_last_role"])
def test_acknowledgement_and_account_access_change_have_a_consistent_history(
    change, owner, person, lead, document, v1
):
    assign_role(lead, document, "technical")
    changes = {"is_active": ""} if change == "deactivate" else {"groups": []}
    save = drawn_page(owner, person, **changes)

    def acknowledge():
        try:
            return ack(person, document, v1)
        except PermissionDenied:
            return None

    saved, signed = together(save, acknowledge)
    assert saved.status_code == 302
    current = ReadingRequest.objects.get(version=v1, person=person)
    change_event = AuditEvent.objects.get(action="account.updated", object_id=str(person.pk))
    if signed is None:
        assert current.sign_off_id is None
        assert not AuditEvent.objects.filter(action="document.reading_acknowledged").exists()
    else:
        assert current.sign_off_id == signed.sign_off_id
        assert current.acknowledged_at <= change_event.occurred_at
        assert "Technical staff" in current.sign_off.signer_roles
    assert not reading.to_read(fresh(person), current.asked_on).exists()


def test_account_page_and_relation_manager_coordinate_before_a_duplicate_grant(person, grant_page):
    """Observe each grant separately. If they don't take the account gate first, acquiring the
    reading lock and the same unique membership in opposite orders can make each wait for the other.
    """
    role = Group.objects.get(name="supervisor")
    membership_table = connection.ops.quote_name(User.groups.through._meta.db_table)
    person_gate = [ACCESS_GATE, person.pk % INT4]

    def observed_order(work):
        steps = []

        def observe(execute, sql, params, many, context):
            if "pg_advisory_xact_lock(" in sql and list(params or ()) == person_gate:
                step = "account gate"
            elif "pg_advisory_xact_lock(" in sql and list(params or ()) == [reading.AUDIENCE_LOCK]:
                step = "reading lock"
            elif sql.startswith(f"INSERT INTO {membership_table} "):
                step = "membership"
            else:
                return execute(sql, params, many, context)
            if step not in steps:
                steps.append(step)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(observe):
            work()
        assert person.groups.filter(pk=role.pk).exists()
        return steps

    page_order = observed_order(grant_page)
    person.groups.remove(role)
    manager_order = observed_order(lambda: person.groups.add(role))

    def coordinated_first(order):
        return set(order[: order.index("membership")])

    assert coordinated_first(page_order) & coordinated_first(manager_order) or (
        "reading lock" in coordinated_first(page_order)
    ) == ("reading lock" in coordinated_first(manager_order)), {
        "account page": page_order,
        "relation manager": manager_order,
    }
