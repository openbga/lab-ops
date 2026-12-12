"""Synthetic role grants through the real relation managers and administration pages."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue

import pytest
from django.contrib.auth.models import Group
from django.db import connection, transaction
from django.db.models.signals import m2m_changed
from django.urls import reverse

from accounts.models import User
from accounts.setup import setup_lab
from accounts.tests.test_confirm_identity import account_change
from core.models import AuditEvent
from documents import reading, services
from documents.models import ReadingRequest

from .test_concurrency import in_thread
from .test_reading_requests import release
from .test_reading_roles import asked_events, assign_role, group_of, http_for
from .test_reading_roles_round1_resolution import AUDIENCE_HIGH, AUDIENCE_LOW, MEMBERSHIPS, order_of
from .test_review_reading_round1_writers import wait_for_finish_or_block
from .test_review_reviews_round1_concurrent import backend_pid
from .test_reviews import new_document

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def effective(module_on, lead, director, team, pdf):
    document = new_document(lead, team)
    day = services.laboratory_today()
    version = release(lead, director, document, pdf, "1", day - timedelta(days=4))
    return document, version


def holds_audience():
    """Observe the current connection's granted lock without acquiring it."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT FROM pg_locks WHERE pid = pg_backend_pid() "
            "AND locktype = 'advisory' AND classid = %s AND objid = %s "
            "AND objsubid = 1 AND mode = 'ExclusiveLock' AND granted)",
            [AUDIENCE_HIGH, AUDIENCE_LOW],
        )
        return cursor.fetchone()[0]


@pytest.mark.parametrize("side", ["account", "group"])
def test_already_present_membership_is_a_noop_on_either_side(effective, lead, make_user, side):
    document, version = effective
    person = make_user("continuing-reader", "technical")
    role = group_of("account_manager")
    assign_role(lead, document, role.name)
    person.groups.add(role)
    request = ReadingRequest.objects.get(person=person, version=version)
    (original,) = asked_events(document)

    def repeat():
        if side == "account":
            person.groups.add(role, role.pk)
        else:
            role.user_set.add(person, person.pk)

    assert order_of(repeat) == []
    assert ReadingRequest.objects.get(person=person, version=version).pk == request.pk
    assert [event.pk for event in asked_events(document)] == [original.pk]


def test_existing_role_and_new_custom_groups_only_write_custom_memberships(
    effective, lead, make_user
):
    document, version = effective
    person = make_user("already-in-role", "technical")
    tech = group_of("technical")
    shifts = [Group.objects.create(name=name) for name in ("Morning shift", "Afternoon shift")]
    assign_role(lead, document, tech.name)
    before = [e.pk for e in asked_events(document)]
    assert order_of(lambda: person.groups.set([tech, *shifts])) == ["membership"]
    assert set(person.groups.values_list("pk", flat=True)) == {g.pk for g in [tech, *shifts]}
    assert ReadingRequest.objects.filter(version=version, person=person).count() == 1
    assert [e.pk for e in asked_events(document)] == before


@pytest.mark.parametrize("record_actor", [False, True], ids=["fallback", "recorded"])
def test_one_bulk_grant_uses_one_day_after_the_membership_and_lock(
    effective, lead, director, pdf, make_user, monkeypatch, record_actor
):
    document, current = effective
    today = services.laboratory_today()
    tomorrow = today + timedelta(days=1)
    future = release(lead, director, document, pdf, "2", today, effective=tomorrow)
    role = group_of("account_manager")
    assign_role(lead, document, role.name)
    continuing = make_user("continuing", role.name)
    first = make_user("new-first", "technical")
    second = make_user("new-second", "technical")
    if record_actor:
        role.changed_by = lead
    original_events = [event.pk for event in asked_events(document)]
    clock_samples = []

    def day_at_read():
        clock_samples.append((holds_audience(), role.user_set.count()))
        return today if len(clock_samples) == 1 else tomorrow

    monkeypatch.setattr(services, "laboratory_today", day_at_read)
    role.user_set.add(continuing, first, second)
    assert clock_samples == [(True, 3)]
    expected = {(current.pk, today), (future.pk, tomorrow)}
    for person in (first, second):
        assert (
            set(ReadingRequest.objects.filter(person=person).values_list("version_id", "asked_on"))
            == expected
        )
    new_events = [e for e in asked_events(document) if e.pk not in original_events]
    assert len(new_events) == (2 if record_actor else 4)
    for version in (current, future):
        grants = [e for e in new_events if e.after["version"] == version.pk]
        if record_actor:
            assert [(e.actor_id, e.after["people"], e.reason) for e in grants] == [
                (lead.pk, sorted([first.pk, second.pk]), reading.READING_DELIVERY_REASON)
            ]
        else:
            assert {(e.actor_id, tuple(e.after["people"]), e.reason) for e in grants} == {
                (person.pk, (person.pk,), reading.ROLE_GIVEN_WITHOUT_ACTOR)
                for person in (first, second)
            }


@pytest.mark.parametrize("side", ["account", "group"])
def test_abort_after_pre_add_releases_the_lock_and_leaves_a_clean_retry(
    effective, lead, make_user, side
):
    document, version = effective
    role = group_of("account_manager")
    target = make_user("retries", "technical")
    assign_role(lead, document, role.name)

    def give():
        if side == "account":
            target.groups.add(role)
        else:
            role.user_set.add(target)

    def abort_before_insert(sender, action, **kwargs):
        if action == "pre_add":
            assert holds_audience()
            assert not target.groups.filter(pk=role.pk).exists()
            raise RuntimeError("Synthetic cancellation before membership")

    with transaction.atomic():
        sender = User.groups.through
        m2m_changed.connect(abort_before_insert, sender=sender)
        try:
            with pytest.raises(RuntimeError, match="Synthetic cancellation"), transaction.atomic():
                give()
        finally:
            m2m_changed.disconnect(abort_before_insert, sender=sender)
        assert not holds_audience()
        assert not target.groups.filter(pk=role.pk).exists()
        assert not ReadingRequest.objects.filter(version=version, person=target).exists()
        assert not asked_events(document)
        give()
    assert not holds_audience()
    assert (
        ReadingRequest.objects.get(version=version, person=target).asked_on
        == services.laboratory_today()
    )
    (event,) = asked_events(document)
    assert event.actor_id == target.pk
    assert event.after["people"] == [target.pk]


@pytest.mark.parametrize(
    "path",
    [
        "account.groups.add",
        "group.user_set.add",
        pytest.param(
            "account page",
            marks=pytest.mark.xfail(
                strict=True,
                reason="Adopted, documented limit (docs/architecture.md, Reading): the account "
                "page reads which of the groups it adds are roles when its form is checked and "
                "holds no group's row then, so a group renamed to a role's name after that check "
                "is seen as a role only when its membership is written.",
            ),
        ),
        "mixed group grant",
    ],
)
def test_role_lock_is_already_held_at_the_write_if_a_group_is_renamed_during_a_grant(
    effective, lead, make_user, path
):
    """Let the group page rename a custom group after validation, before the grant writes.
    A grant that keeps the old name stable may legitimately finish before the rename."""
    document, version = effective
    name = "account_manager"
    assert not Group.objects.filter(name=name).exists()
    shift = Group.objects.create(name="Review shift")
    target = make_user("on-review-shift", "technical")
    owner = make_user("review-owner", is_staff=True, is_superuser=True)
    assign_role(lead, document, name)
    group_page = reverse("admin:auth_group_change", args=[shift.pk])
    group_browser, account_browser = http_for(owner), http_for(owner)
    assert group_browser.get(group_page).status_code == 200
    account_table = connection.ops.quote_name(User._meta.db_table)
    write = (
        f"UPDATE {account_table} SET " if path == "account page" else f"INSERT INTO {MEMBERSHIPS} "
    )
    rename_pid = Queue()
    grant_pid = backend_pid()
    observations = []

    def rename():
        rename_pid.put(backend_pid())
        result = group_browser.post(group_page, {"name": name, "permissions": []})
        assert result.status_code == 302

    with ThreadPoolExecutor(max_workers=1) as pool:

        def observe(execute, sql, params, many, context):
            if sql.startswith(write) and not observations:
                pending = pool.submit(in_thread(rename))
                wait_for_finish_or_block(pending, rename_pid.get(timeout=10), grant_pid)
                renamed = Group.objects.filter(pk=shift.pk, name=name).exists()
                observations.append((pending, renamed, holds_audience()))
            return execute(sql, params, many, context)

        with connection.execute_wrapper(observe):
            if path == "account page":
                response = account_change(
                    account_browser, target, groups=[group_of("technical").pk, shift.pk]
                )
                assert response.status_code == 302
            elif path == "account.groups.add":
                target.groups.add(shift)
            elif path == "mixed group grant":
                # The other new group is already a role at pre_add.
                target.groups.add(shift, group_of("client_services"))
            else:
                shift.user_set.add(target)

    ((pending, role_at_write, held_at_write),) = observations
    pending.result()
    assert target.groups.filter(pk=shift.pk, name=name).exists()
    requests = ReadingRequest.objects.filter(version=version, person=target)
    assert requests.count() == int(role_at_write)
    assert len(asked_events(document)) == int(role_at_write)
    if role_at_write:
        assert held_at_write, (
            f"{path}: group already had the role name at the write, reading lock absent"
        )


@pytest.mark.xfail(
    strict=True,
    reason="Adopted, documented limit (docs/architecture.md, accounts): setup_lab and the account "
    "page each take the account's gate, so each records only its own additions; a role given at "
    "that moment by a path that takes no gate can be recorded by setup_lab as its own too.",
)
def test_setup_reports_only_roles_it_added_when_another_grant_commits_first(
    effective, lead, make_user
):
    document, version = effective
    setup_lab(username=lead.username, lab_name="Round two laboratory", update_lab=True)
    role = group_of("account_manager")
    assign_role(lead, document, role.name)
    person = make_user("same-role-reader", "technical")
    person.changed_by = lead
    setup_pid = Queue()

    def run_setup():
        setup_pid.put(backend_pid())
        return setup_lab(username=person.username, roles=[role.name])

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            person.groups.add(role)
            pending = pool.submit(in_thread(run_setup))
            wait_for_finish_or_block(pending, setup_pid.get(timeout=10), backend_pid())
        result = pending.result(timeout=15)

    assert person.groups.filter(pk=role.pk).count() == 1
    assert ReadingRequest.objects.filter(person=person, version=version).count() == 1
    (event,) = asked_events(document)
    assert (event.actor_id, event.after["people"]) == (lead.pk, [person.pk])
    changes = list(
        AuditEvent.objects.filter(
            action="setup.account_roles_added", object_id=str(person.pk)
        ).values_list("after__groups", flat=True)
    )
    assert (result.changed, changes) == (False, []), (
        f"The relation manager gave {role.name} first. setup_lab reported changed={result.changed} "
        f"and recorded groups {changes}."
    )
