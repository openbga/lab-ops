"""Role-based reading obligations in normal account and document workflows, on synthetic data."""

import csv
import io
import json
import logging
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.db import transaction
from django.urls import reverse

from accounts.models import User
from accounts.setup import setup_lab
from accounts.tests.test_admin import add_user
from core.models import LabModule
from documents import reading, services
from documents.models import ReadingRequest
from teams.services import add_member, remove_member

from .test_reading_requests import ack, assign, events, release, remove
from .test_reading_roles import asked_events, assign_role, group_of, http_for, page_data
from .test_reviews import at, new_document

pytestmark = pytest.mark.django_db


@pytest.fixture
def doc(module_on, lead, team):
    return new_document(lead, team)


@pytest.fixture
def owner(make_user):
    return make_user("review-owner", "admin", is_staff=True, is_superuser=True)


def set_groups_on_account_page(client, account, groups):
    url = reverse("admin:accounts_user_change", args=[account.pk])
    form = client.get(url).context["adminform"].form
    response = client.post(url, page_data(form, groups=[group.pk for group in groups]))
    assert response.status_code == 302


@pytest.mark.parametrize(
    "path",
    ["admin-add", "admin-change", "setup-new", "setup-existing", "groups-add", "reverse", "set"],
)
def test_role_grant_paths_ask_for_today_and_the_scheduled_day(
    path, doc, lead, director, owner, make_user, pdf
):
    today = services.laboratory_today()
    tomorrow = today + timedelta(days=1)
    current = release(lead, director, doc, pdf, "1", today)
    future = release(lead, director, doc, pdf, "2", today, effective=tomorrow)
    role = group_of("account_manager")
    assign_role(lead, doc, role.name)
    username = "review-reader"
    if path == "admin-add":
        response = add_user(
            http_for(owner), username=username, email="new-review@example.invalid", groups=[role.pk]
        )
        assert response.status_code == 302
        reader = User.objects.get(username=username)
    elif path in {"setup-new", "setup-existing"}:
        if path == "setup-existing":
            make_user(username, "client_services")
        setup_lab(
            lab_name="Review Laboratory",
            username=username,
            roles=[role.name],
            email="new-review@example.invalid",
            password="synthetic-setup-phrase-712",
        )
        reader = User.objects.get(username=username)
    else:
        reader = make_user(username, "client_services")
        if path == "admin-change":
            set_groups_on_account_page(http_for(owner), reader, [role])
        elif path == "groups-add":
            reader.groups.add(role)
        elif path == "reverse":
            role.user_set.add(reader)
        else:
            reader.groups.set([role])

    assert set(
        ReadingRequest.objects.filter(person=reader).values_list("version_id", "asked_on")
    ) == {
        (current.pk, today),
        (future.pk, tomorrow),
    }
    assert list(reading.to_read(reader, today).values_list("version_id", flat=True)) == [current.pk]
    assert list(reading.to_read(reader, tomorrow).values_list("version_id", flat=True)) == [
        future.pk
    ]
    expected_actor = owner if path.startswith("admin-") else reader
    expected_reason = (
        reading.READING_DELIVERY_REASON
        if path.startswith("admin-")
        else reading.ROLE_GIVEN_WITHOUT_ACTOR
    )
    found = asked_events(doc)
    assert len(found) == 2
    by_version = {event.after["version"]: event for event in found}
    for version, day in ((current, today), (future, tomorrow)):
        event = by_version[version.pk]
        assert (event.actor_id, event.reason) == (expected_actor.pk, expected_reason)
        assert event.after == {
            "version": version.pk,
            "people": [reader.pk],
            "asked_on": day.isoformat(),
            "because": "role",
            "roles": [role.name],
        }


def test_late_role_grant_respects_chain_for_current_and_future_versions(
    doc, lead, director, pdf, make_user
):
    today = services.laboratory_today()
    first_day = today - timedelta(days=6)
    first = release(lead, director, doc, pdf, "1", first_day)
    previous = make_user("previous-reader", "client_services")
    newcomer = make_user("first-time-reader", "client_services")
    with at(first_day):
        named, _ = assign(lead, doc, person=previous)
        ack(previous, doc, first)
        remove(lead, doc, named)
    release(lead, director, doc, pdf, "2", today - timedelta(days=4), needs_reading=False)
    current = release(lead, director, doc, pdf, "3", today, needs_reading=False)
    future = release(
        lead,
        director,
        doc,
        pdf,
        "4",
        today,
        effective=today + timedelta(days=2),
        needs_reading=False,
    )
    role = group_of("account_manager")
    assign_role(lead, doc, role.name)
    role.user_set.add(previous, newcomer)
    assert set(
        ReadingRequest.objects.filter(person=previous).values_list("version_id", flat=True)
    ) == {first.pk}
    assert set(
        ReadingRequest.objects.filter(person=newcomer).values_list("version_id", flat=True)
    ) == {current.pk, future.pk}
    grants = [event for event in asked_events(doc) if event.after["because"] == "role"]
    assert [(event.actor_id, event.after["people"]) for event in grants] == [
        (newcomer.pk, [newcomer.pk]),
        (newcomer.pk, [newcomer.pk]),
    ]


def test_combined_assignments_role_loss_and_regain_match_list_counts_page_and_csv(
    doc, lead, director, make_user, team, pdf
):
    today = services.laboratory_today()
    version = release(lead, director, doc, pdf, "1", today)
    reader = make_user("overlap-reader", "client_services")
    manager = group_of("account_manager")
    member = add_member(actor=lead, team=team, user=reader)
    assign(lead, doc, team=team)
    named, _ = assign(lead, doc, person=reader)
    assign_role(lead, doc, manager.name)
    reader.groups.add(manager)
    request = ReadingRequest.objects.get(person=reader, version=version)
    reader_http, lead_http = http_for(reader), http_for(lead)

    def check(status, in_list):
        version_page = lead_http.get(
            reverse("documents:version-reading", args=[doc.pk, version.pk])
        )
        assert version_page.status_code == 200
        (row,) = version_page.context["requests"]
        assert (row.pk, row.status) == (request.pk, status)
        assert version_page.context["counts"][status] == 1
        detail = lead_http.get(reverse("documents:detail", args=[doc.pk]))
        (panel,) = detail.context["reading_rows"]
        assert panel["counts"] == version_page.context["counts"]
        csv_page = lead_http.get(
            reverse("documents:version-reading-export", args=[doc.pk, version.pk])
        )
        assert csv_page.status_code == 200
        (csv_row,) = csv.DictReader(io.StringIO(csv_page.content.decode("utf-8-sig")))
        assert (csv_row["Username"], csv_row["Status"], csv_row["Asked from"]) == (
            reader.username,
            reading.STATUS_LABELS[status],
            today.isoformat(),
        )
        listed = reader_http.get(reverse("documents:to-read")).context["page_obj"]
        assert [row.pk for row in listed] == ([request.pk] if in_list else [])

    reader.groups.remove(manager)
    check(reading.WAITING, True)
    remove(lead, doc, named)
    check(reading.WAITING, True)
    remove_member(actor=lead, membership=member, reason="Rotation completed.")
    check(reading.NO_LONGER, False)
    reader.groups.set([manager])
    check(reading.WAITING, True)
    assert len(asked_events(doc)) == 1


def test_group_side_grant_after_a_custom_group_acquires_the_role_name(
    doc, lead, director, owner, make_user, pdf
):
    """A rename asks nobody. A later addition through that group asks its new member."""
    today = services.laboratory_today()
    version = release(lead, director, doc, pdf, "1", today)
    role = "account_manager"
    Group.objects.filter(name=role).delete()
    group = Group.objects.create(name="Review shift")
    existing = make_user("prior-member", "client_services")
    newcomer = make_user("new-member", "client_services")
    group.user_set.add(existing)
    assign_role(lead, doc, role)

    page = reverse("admin:auth_group_change", args=[group.pk])
    response = http_for(owner).post(page, {"name": role, "permissions": []})
    assert response.status_code == 302
    assert Group.objects.get(pk=group.pk).name == role
    assert not ReadingRequest.objects.filter(version=version).exists()

    group.user_set.add(newcomer)
    assert set(reading.assigned_people(doc)) == {existing.pk, newcomer.pk}
    asked = list(
        ReadingRequest.objects.filter(version=version).values_list("person__username", flat=True)
    )
    assert asked == [newcomer.username]


def test_switch_and_rollback_keep_role_membership_requests_and_events_together(
    doc, lead, director, make_user, pdf
):
    today = services.laboratory_today()
    version = release(lead, director, doc, pdf, "1", today)
    reader = make_user("on-return", "client_services")
    role = group_of("account_manager")
    assign_role(lead, doc, role.name)
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    with transaction.atomic():
        reader.groups.add(role)
        assert ReadingRequest.objects.filter(person=reader, version=version).exists()
        assert len(asked_events(doc)) == 1
        transaction.set_rollback(True)
    assert not reader.groups.filter(pk=role.pk).exists()
    assert not ReadingRequest.objects.filter(person=reader, version=version).exists()
    assert not asked_events(doc)
    reader.groups.add(role)
    LabModule.objects.filter(key="documents").update(is_enabled=True)
    assert list(reading.to_read(reader, today).values_list("version_id", flat=True)) == [version.pk]
    assert len(asked_events(doc)) == 1


def test_assignment_and_role_grant_keep_file_content_and_account_details_out_of_notices_and_logs(
    doc, lead, director, make_user, pdf, caplog, mailoutbox, django_capture_on_commit_callbacks
):
    today = services.laboratory_today()
    version = release(lead, director, doc, pdf, "1", today)
    reader = make_user("private-reader", "client_services")
    role = group_of("account_manager")
    caplog.set_level(logging.INFO)
    caplog.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assignment, _ = assign_role(lead, doc, role.name)
        reader.groups.add(role)
        remove(lead, doc, assignment, reason="End of rotation.")
    reading_events = [
        *events(doc, "document.reading_assigned"),
        *asked_events(doc),
        *events(doc, "document.reading_unassigned"),
    ]
    assert len(reading_events) == 3
    assert not mailoutbox
    recorded = json.dumps(
        [(event.before, event.after, event.reason) for event in reading_events], sort_keys=True
    )
    for secret in (
        reader.email,
        reader.password,
        "Synthetic test document.",
        version.original_name,
    ):
        assert secret and secret not in recorded
        assert secret not in caplog.text


def test_grant_during_deactivation_becomes_due_on_reactivation(
    doc, lead, director, owner, make_user, pdf
):
    today = services.laboratory_today()
    version = release(lead, director, doc, pdf, "1", today)
    role = group_of("account_manager")
    assign_role(lead, doc, role.name)
    reader = make_user("returning-reader", "client_services")
    url = reverse("admin:accounts_user_change", args=[reader.pk])
    http = http_for(owner)
    form = http.get(url).context["adminform"].form
    data = page_data(form, groups=[role.pk])
    del data["is_active"]
    assert http.post(url, data).status_code == 302
    reader.refresh_from_db()
    assert not reader.is_active
    request = ReadingRequest.objects.get(person=reader, version=version)
    assert request.asked_on == today
    assert not reading.to_read(reader, today).exists()
    (standing,) = reading.version_requests(version, today)
    assert standing.status == reading.NO_LONGER
    (event,) = asked_events(doc)
    assert (event.actor_id, event.reason) == (owner.pk, reading.READING_DELIVERY_REASON)

    form = http.get(url).context["adminform"].form
    assert http.post(url, page_data(form, is_active="on")).status_code == 302
    reader.refresh_from_db()
    assert reader.is_active
    assert list(reading.to_read(reader, today).values_list("pk", flat=True)) == [request.pk]
    assert [item.pk for item in asked_events(doc)] == [event.pk]


def test_roles_given_together_record_only_each_documents_assigned_roles(
    doc, lead, director, team, make_user, pdf
):
    today = services.laboratory_today()
    other = new_document(lead, team, number="SOP-REVIEW-002")
    roles = [group_of(name) for name in ("account_manager", "client_services")]
    non_role = Group.objects.create(name="Evening shift")
    reader = make_user("mixed-reader")
    first = release(lead, director, doc, pdf, "1", today)
    second = release(lead, director, other, pdf, "1", today)
    for role in roles:
        assign_role(lead, doc, role.name)
    assign_role(lead, other, roles[0].name)
    reader.groups.set([*roles, non_role])
    for document, version, expected_roles in (
        (doc, first, {group.name for group in roles}),
        (other, second, {roles[0].name}),
    ):
        (event,) = asked_events(document)
        assert event.actor_id == reader.pk
        assert event.after["because"] == "role"
        assert event.after["version"] == version.pk
        assert set(event.after["roles"]) == expected_roles
        assert event.after["people"] == [reader.pk]


@pytest.mark.parametrize("retire_in", [0, 2])
def test_new_role_holder_is_not_asked_once_retirement_is_recorded(
    retire_in, doc, lead, director, make_user, pdf
):
    today = services.laboratory_today()
    version = release(lead, director, doc, pdf, "1", today - timedelta(days=1))
    role = group_of("account_manager")
    assign_role(lead, doc, role.name)
    doc.refresh_from_db()
    services.retire_document(
        actor=lead,
        document=doc,
        retired_on=today + timedelta(days=retire_in),
        reason="Review rotation completed.",
        expected_revision=doc.revision,
    )
    reader = make_user("late-arrival", "client_services")
    reader.groups.add(role)
    assert not ReadingRequest.objects.filter(version=version, person=reader).exists()
    assert not asked_events(doc)


def test_one_bulk_grant_uses_one_day_for_both_readers_across_midnight(
    doc, lead, director, make_user, pdf, monkeypatch
):
    today = services.laboratory_today()
    tomorrow = today + timedelta(days=1)
    current = release(lead, director, doc, pdf, "1", today)
    future = release(lead, director, doc, pdf, "2", today, effective=tomorrow)
    role = group_of("account_manager")
    assign_role(lead, doc, role.name)
    first = make_user("first-bulk-reader", "client_services")
    second = make_user("second-bulk-reader", "client_services")

    # One group-side call writes both memberships before its receiver asks anyone.
    # Advance the day after the receiver has written the first person's requests.
    day = today
    monkeypatch.setattr(services, "laboratory_today", lambda: day)
    record_event = reading.record_event

    def record_then_tick(**kwargs):
        nonlocal day
        event = record_event(**kwargs)
        if kwargs["action"] == "document.reading_asked" and kwargs["after"]["version"] == future.pk:
            day = tomorrow
        return event

    monkeypatch.setattr(reading, "record_event", record_then_tick)
    role.user_set.add(first, second)

    def asked(person):
        return dict(
            ReadingRequest.objects.filter(person=person).values_list("version__label", "asked_on")
        )

    assert asked(first) == {current.label: today, future.label: tomorrow}
    assert asked(second) == asked(first)
