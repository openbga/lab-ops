"""Transaction boundaries for role grants and the ordinary work that shares their rows."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.urls import reverse

from accounts.admin import CHANGED_SINCE_DRAWN
from accounts.models import User
from accounts.roles import ROLES
from accounts.setup import setup_lab
from accounts.tests.test_admin import add_user
from core import demo
from core.models import AuditEvent, Lab
from documents import reading
from documents.models import ReadingRequest
from tests.test_review_controlled_documents import document_demo_commands  # noqa: F401

from .test_concurrency import fresh, in_thread
from .test_reading_roles import assign_role
from .test_review_reading_roles_round1_transactions import browser, drawn_page, one_asked, together
from .test_reviews import in_effect, new_document


@pytest.fixture
def release(module_on, lead, director, team, pdf):
    document = new_document(lead, team)
    return document, in_effect(lead, director, document, pdf)


@pytest.fixture
def owner(make_user):
    return make_user("role-review-owner", is_staff=True, is_superuser=True)


@pytest.fixture
def role():
    return Group.objects.get_or_create(name="account_manager")[0]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "path",
    ["new admin", "existing admin", "new setup", "existing setup", "forward", "reverse", "set"],
)
def test_group_page_removes_a_capability_while_an_account_gets_the_group(
    release, role, owner, make_user, lead, path
):
    """The group editor gates existing holders. Each route that joins the group still asks once."""
    document, version = release
    make_user("existing-role-holder", role.name)
    permission = Permission.objects.get(codename="approve_policies")
    role.permissions.add(permission)
    assign_role(lead, document, role.name)

    editor = browser(owner)
    url = reverse("admin:auth_group_change", args=[role.pk])
    assert editor.get(url).status_code == 200
    username = "joining-the-role"
    if path.startswith("new"):
        assert not User.objects.filter(username=username).exists()
    else:
        person = make_user(username, "technical")

    if path == "new admin":
        account_editor = browser(owner)

        def give_role():
            saved = add_user(
                account_editor,
                username=username,
                email=f"{username}@example.invalid",
                groups=[role.pk],
            )
            assert saved.status_code == 302

    elif path == "existing admin":
        save = drawn_page(
            owner, person, groups=[*person.groups.values_list("pk", flat=True), role.pk]
        )

        def give_role():
            assert save().status_code == 302

    elif path.endswith("setup"):
        Lab.objects.get_or_create(pk=1, defaults={"name": "Synthetic review laboratory"})

        def give_role():
            result = setup_lab(
                username=username,
                email=f"{username}@example.invalid",
                password="orchard harbor lantern 804",
                roles=[role.name],
            )
            assert result.changed

    elif path == "forward":

        def give_role():
            person.groups.add(role)
    elif path == "reverse":

        def give_role():
            role.user_set.add(person)
    else:

        def give_role():
            person.groups.set([role])

    group_saved, _ = together(lambda: editor.post(url, {"permissions": []}), give_role)
    assert group_saved.status_code == 302
    assert not role.permissions.filter(pk=permission.pk).exists()
    person = User.objects.get(username=username)
    assert person.groups.filter(pk=role.pk).exists()
    one_asked(person, version)
    group_event = AuditEvent.objects.get(action="group.updated", object_id=str(role.pk))
    assert group_event.actor_id == owner.pk
    assert group_event.before["permissions"] == ["accounts.approve_policies"]
    assert group_event.after["permissions"] == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("new_account", [True, False], ids=["new-account", "existing-account"])
def test_setup_edits_lab_and_gives_a_role_while_document_is_assigned(
    new_account, role, release, lead, make_user
):
    document, version = release
    username = "setup-grant-reader"
    lab, _ = Lab.objects.get_or_create(pk=1, defaults={"name": "Synthetic laboratory"})
    if not new_account:
        make_user(username, "technical")
    result, _ = together(
        lambda: setup_lab(
            lab_name="Renamed synthetic laboratory",
            update_lab=True,
            username=username,
            email=f"{username}@example.invalid",
            password="orchard harbor lantern 804",
            roles=[role.name],
        ),
        lambda: assign_role(lead, document, role.name),
    )
    assert result.changed
    assert fresh(lab).name == "Renamed synthetic laboratory"
    reader = User.objects.get(username=username)
    assert role.user_set.filter(pk=reader.pk).exists()
    one_asked(reader, version)


@contextmanager
def observe_before_first_role_write(observe):
    """Observe the first role membership insert without holding a row on the observer connection."""
    table = connection.ops.quote_name(User.groups.through._meta.db_table)
    seen = False

    def wrap(execute, sql, params, many, context):
        nonlocal seen
        if sql.startswith(f"INSERT INTO {table} ") and not seen:
            seen = True
            observe()
        return execute(sql, params, many, context)

    with connection.execute_wrapper(wrap):
        yield
    assert seen


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("path", ["account add page", "new account in setup"])
def test_new_account_and_its_reading_request_become_visible_together(
    path, release, lead, role, owner
):
    document, version = release
    assign_role(lead, document, role.name)
    username = "fresh-synthetic-reader"
    email = f"{username}@example.invalid"
    form_browser = browser(owner)
    at_membership, observed = Event(), Event()

    def check_before_commit():
        assert at_membership.wait(timeout=15)
        try:
            assert not User.objects.filter(username=username).exists()
            assert not ReadingRequest.objects.filter(
                version=version, person__username=username
            ).exists()
        finally:
            observed.set()

    def announce():
        # The writer can see its own new account, but no request or membership for it yet.
        assert User.objects.filter(username=username).exists()
        assert not User.groups.through.objects.filter(user__username=username).exists()
        assert not ReadingRequest.objects.filter(
            version=version, person__username=username
        ).exists()
        at_membership.set()
        assert observed.wait(timeout=15)

    with ThreadPoolExecutor(1) as pool:
        checked = pool.submit(in_thread(check_before_commit))
        with observe_before_first_role_write(announce):
            if path == "account add page":
                saved = add_user(form_browser, username=username, email=email, groups=[role.pk])
                assert saved.status_code == 302
            else:
                setup_lab(
                    lab_name="Synthetic laboratory",
                    username=username,
                    email=email,
                    password="orchard harbor lantern 804",
                    roles=[role.name],
                )
        checked.result(timeout=15)
    person = User.objects.get(username=username)
    assert person.groups.filter(pk=role.pk).exists()
    one_asked(person, version)


@pytest.mark.django_db
def test_first_demo_seed_holds_its_table_guard_and_audience_before_granting_roles(
    document_demo_commands,  # noqa: F811
):
    assert demo.nonempty_tables() == []
    table = connection.ops.quote_name(User.groups.through._meta.db_table)
    steps = []

    def observe(execute, sql, params, many, context):
        if sql.startswith("LOCK TABLE ") and table in sql and "SHARE ROW EXCLUSIVE" in sql:
            steps.append("table guard")
        elif "pg_advisory_xact_lock(" in sql and list(params or ()) == [reading.AUDIENCE_LOCK]:
            steps.append("reading lock")
        elif sql.startswith(f"INSERT INTO {table} "):
            assert "table guard" in steps and "reading lock" in steps, steps
            steps.append("membership")
        return execute(sql, params, many, context)

    with connection.execute_wrapper(observe):
        document_demo_commands("seed_demo")
    assert steps.index("table guard") < steps.index("reading lock") < steps.index("membership")
    roles_written = set(
        User.objects.filter(username__startswith="demo_").values_list("groups__name", flat=True)
    )
    assert set(ROLES) <= roles_written


@pytest.mark.django_db(transaction=True)
def test_replacing_roles_and_deactivating_the_reader_preserve_both_changes(
    release, role, owner, make_user, lead
):
    """set() replaces an old role under the same recipient gate as the account-page save."""
    document, version = release
    assign_role(lead, document, role.name)
    person = make_user("changing-shifts", "technical")
    save = drawn_page(owner, person, is_active="")
    saved, _ = together(save, lambda: fresh(person).groups.set([role]))
    if saved.status_code == 200:
        assert CHANGED_SINCE_DRAWN in saved.context["adminform"].form.non_field_errors()
        saved = drawn_page(owner, fresh(person), is_active="")()
    assert saved.status_code == 302
    assert not fresh(person).is_active
    assert list(person.groups.values_list("pk", flat=True)) == [role.pk]
    one_asked(person, version)
    assert not reading.to_read(fresh(person), version.effective_from).exists()
