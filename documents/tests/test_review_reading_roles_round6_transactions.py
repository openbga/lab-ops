"""Group name locks beside ordinary account, group, setup, desk and team work on synthetic rows."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from queue import Queue

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import connection, transaction
from django.urls import reverse

from accounts.acting import ACCESS_GATE, INT4
from accounts.models import User
from accounts.setup import setup_lab
from accounts.tests.test_admin import add_user
from core.models import AuditEvent, Lab
from desk import services as desk
from desk.tests.test_contract import new_request
from documents import reading
from documents.models import ReadingRequest
from taxonomy.models import RequestCategory
from teams.models import TeamMembership
from teams.services import add_member

from .test_concurrency import fresh, in_thread
from .test_reading_requests import assign
from .test_reading_roles import assign_role
from .test_review_reading_roles_round1_transactions import browser, drawn_page, one_asked
from .test_review_reading_roles_round3_transactions import (
    assert_blocked_by_this_transaction,
    run_with_lock_observation,
)
from .test_reviews import in_effect, new_document

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def owner(make_user):
    return make_user("round-six-owner", is_staff=True, is_superuser=True)


@pytest.fixture
def released(lead, director, team, pdf, module_on):
    document = new_document(lead, team)
    return document, in_effect(lead, director, document, pdf)


def group_to_test(kind):
    name = "Round six custom group" if kind == "custom" else "account_manager"
    return Group.objects.get_or_create(name=name)[0]


def removal_page(owner, group):
    permission = Permission.objects.get(codename="approve_policies")
    group.permissions.add(permission)
    http = browser(owner)
    url = reverse("admin:auth_group_change", args=[group.pk])
    assert http.get(url).status_code == 200
    return partial(http.post, url, {"name": group.name, "permissions": []})


def grant_call(path, make_user, owner, group, *, username="round-six-recipient"):
    """Prepare the ordinary caller, including its drawn account page where applicable."""
    email = f"{username}@example.invalid"
    if path in {"setup new", "setup existing"}:
        Lab.objects.get_or_create(pk=1, defaults={"name": "Synthetic review lab"})
        if path == "setup existing":
            make_user(username, "technical")
        return partial(
            setup_lab,
            username=username,
            email=email,
            password="archipelago citrus parcel 326",
            roles=[group.name],
        )
    if path == "account add":
        return partial(add_user, browser(owner), username=username, email=email, groups=[group.pk])
    person = make_user(username, "technical")
    if path == "account change":
        return drawn_page(
            owner, person, groups=[*person.groups.values_list("pk", flat=True), group.pk]
        )
    if path == "set":
        return partial(person.groups.set, [*person.groups.all(), group])
    if path == "reverse":
        return partial(group.user_set.add, person)
    return partial(person.groups.add, group)


def at_group_lock(work, group, strength, announced):
    """Signal from the worker when it sends its group-row lock query."""
    table = connection.ops.quote_name(Group._meta.db_table)

    def observe(execute, sql, params, many, context):
        if table in sql and sql.endswith(strength):
            ids = params[0] if isinstance(params[0], (list, tuple)) else params
            if group.pk in ids:
                announced.put(connection.connection.info.backend_pid)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(observe):
        return work()


def assert_response_ok(result):
    if hasattr(result, "status_code"):
        assert result.status_code == 302


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("account add", "custom"),
        ("account add", "role"),
        ("account change", "custom"),
        ("account change", "role"),
        ("setup new", "role"),
        ("setup existing", "role"),
        ("forward", "custom"),
        ("reverse", "role"),
        ("set", "custom"),
    ],
)
def test_group_permission_save_completes_before_a_grant_waiting_for_its_name(
    path, kind, released, lead, make_user, owner
):
    document, version = released
    group = group_to_test(kind)
    make_user("already-in-group", group.name)
    assign_role(lead, document, "account_manager")
    remove_permission = removal_page(owner, group)
    give = grant_call(path, make_user, owner, group)
    announced = Queue()
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert remove_permission().status_code == 302
            giving = pool.submit(
                in_thread(partial(at_group_lock, give, group, "FOR SHARE", announced))
            )
            assert_blocked_by_this_transaction(giving, announced)
            assert not group.user_set.filter(username="round-six-recipient").exists()
        assert_response_ok(giving.result(timeout=15))
    recipient = User.objects.get(username="round-six-recipient")
    assert group.user_set.filter(pk=recipient.pk).exists()
    assert not group.permissions.exists()
    assert (
        AuditEvent.objects.filter(
            action="group.updated", object_id=str(group.pk), actor=owner
        ).count()
        == 1
    )
    if kind == "role":
        one_asked(recipient, version)
    else:
        assert not ReadingRequest.objects.filter(person=recipient).exists()


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("forward", "custom"),
        ("reverse", "role"),
        ("account change", "custom"),
        ("account add", "role"),
        ("setup existing", "role"),
    ],
)
def test_a_group_permission_removal_waits_for_a_grant_that_holds_the_name(
    path, kind, released, lead, make_user, owner
):
    document, version = released
    group = group_to_test(kind)
    make_user("existing-group-member", group.name)
    assign_role(lead, document, "account_manager")
    remove_permission = removal_page(owner, group)
    give = grant_call(path, make_user, owner, group)
    announced = Queue()
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert_response_ok(give())
            changing = pool.submit(
                in_thread(
                    partial(at_group_lock, remove_permission, group, "FOR NO KEY UPDATE", announced)
                )
            )
            assert_blocked_by_this_transaction(changing, announced)
            assert group.permissions.exists()
        assert changing.result(timeout=15).status_code == 302
    recipient = User.objects.get(username="round-six-recipient")
    assert group.user_set.filter(pk=recipient.pk).exists()
    assert not group.permissions.exists()
    if kind == "role":
        one_asked(recipient, version)
    else:
        assert not ReadingRequest.objects.filter(person=recipient).exists()


@pytest.mark.parametrize("path", ["account change", "setup existing"])
def test_removing_a_group_permission_takes_an_existing_members_gate(
    path, released, lead, owner, make_user
):
    document, version = released
    group = group_to_test("custom")
    recipient = make_user("role-recipient", "technical", group.name)
    role = group_to_test("role")
    assign_role(lead, document, role.name)
    remove_permission = removal_page(owner, group)
    if path == "account change":
        save = drawn_page(
            owner, recipient, groups=[*recipient.groups.values_list("pk", flat=True), role.pk]
        )
    else:
        Lab.objects.get_or_create(pk=1, defaults={"name": "Synthetic review lab"})
        save = partial(setup_lab, username=recipient.username, roles=[role.name])
    announced = Queue()
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert_response_ok(save())
            changing = pool.submit(
                in_thread(
                    partial(
                        run_with_lock_observation,
                        remove_permission,
                        [ACCESS_GATE, recipient.pk % INT4],
                        announced,
                    )
                )
            )
            assert_blocked_by_this_transaction(changing, announced)
        assert changing.result(timeout=15).status_code == 302
    assert not group.permissions.exists()
    assert set(recipient.groups.values_list("name", flat=True)) == {
        "technical",
        group.name,
        role.name,
    }
    one_asked(recipient, version)


@pytest.mark.parametrize("group_kind", ["custom", "role"])
@pytest.mark.parametrize("operation", ["ticket", "team"])
@pytest.mark.parametrize("first", ["grant", "operation"])
def test_ticket_and_team_work_beside_another_accounts_grant(
    first, operation, group_kind, released, lead, team, make_user
):
    document, version = released
    group = group_to_test(group_kind)
    assignee = make_user("desk-assignee", "technical", group.name)
    newcomer = make_user("separate-group-recipient", "technical")
    grant = partial(newcomer.groups.add, group)
    assign_role(lead, document, "account_manager")
    if operation == "ticket":
        TeamMembership.objects.create(team=team, user=assignee)
        parent = RequestCategory.objects.create(key="review-group", name="Review group")
        category = RequestCategory.objects.create(
            key="review-child", name="Review child", parent=parent
        )
        ticket = new_request(lead, category)
        change = partial(
            desk.assign,
            actor=lead,
            request=ticket,
            expected_revision=ticket.revision,
            team=team,
            assignee=assignee,
        )
    else:
        assign(lead, document, team=team)
        change = partial(add_member, actor=lead, team=team, user=assignee)
    opener, follower = (grant, change) if first == "grant" else (change, grant)
    # The ticket's KEY SHARE on the assignee's groups is compatible with the grant's SHARE.
    # The team and a laboratory role also write the reading audience, so they take turns there.
    shares_audience = operation == "team" and group_kind == "role"
    announced = Queue()
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            opener()
            if shares_audience:
                later = pool.submit(
                    in_thread(
                        partial(
                            run_with_lock_observation, follower, [reading.AUDIENCE_LOCK], announced
                        )
                    )
                )
                assert_blocked_by_this_transaction(later, announced)
            else:
                later = pool.submit(in_thread(follower))
                later.result(timeout=15)
        later.result(timeout=15)
    assert group.user_set.filter(pk=newcomer.pk).exists()
    if group_kind == "role":
        one_asked(newcomer, version)
    else:
        assert not ReadingRequest.objects.filter(person=newcomer).exists()
    if operation == "ticket":
        assert fresh(ticket).assignee_id == assignee.pk
        assert (
            AuditEvent.objects.filter(action="request.assigned", object_id=str(ticket.pk)).count()
            == 1
        )
    else:
        assert TeamMembership.objects.filter(team=team, user=assignee).exists()
        one_asked(assignee, version)
