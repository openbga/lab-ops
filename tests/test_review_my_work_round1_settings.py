"""Independent checks of the Dashboard settings form on synthetic laboratory data."""

from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from threading import Barrier, Event

import pytest
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.urls import reverse

from core import dashboard_settings
from core.models import AuditEvent, DashboardSettings

pytestmark = pytest.mark.django_db


class SettingsInputs(HTMLParser):
    """Collect the settings controls as submitted by the rendered form."""

    def __init__(self, response):
        super().__init__()
        self.values = {}
        self.reading_reason = False
        self.feed(response.content.decode())
        self.close()
        assert self.values.keys() == {
            "expected_revision",
            "waiting_on_client_days",
            "complaint_days",
            "reason",
        }
        # HTML strips a single initial newline after the textarea start tag.
        self.values["reason"] = self.values["reason"].removeprefix("\n")

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        name = attrs.get("name")
        if tag == "input" and name in (
            "expected_revision",
            "waiting_on_client_days",
            "complaint_days",
        ):
            assert name not in self.values
            self.values[name] = attrs["value"]
        if tag == "textarea" and name == "reason":
            assert name not in self.values
            self.values[name] = ""
            self.reading_reason = True

    def handle_data(self, data):
        if self.reading_reason:
            self.values["reason"] += data

    def handle_endtag(self, tag):
        if tag == "textarea":
            self.reading_reason = False


def open_settings(person):
    session = Client()
    session.force_login(person)
    response = session.get(reverse("dashboard-settings"))
    assert response.status_code == 200
    return session, SettingsInputs(response).values


def save(session, fields, **edits):
    return session.post(reverse("dashboard-settings"), fields | edits)


def events():
    return AuditEvent.objects.filter(action="lab.dashboard_settings_changed").order_by(
        "occurred_at", "pk"
    )


@pytest.mark.parametrize("invalid_first", [False, True], ids=["stale", "out-of-range"])
def test_redrawn_form_can_be_submitted_with_its_visible_inputs(staff, invalid_first):
    first = staff("willow", "admin")
    second = staff("alder", "admin")
    session, opened = open_settings(first)
    colleague, also_opened = open_settings(second)
    changed = save(colleague, also_opened, waiting_on_client_days="1", reason="First review")
    assert changed.status_code == 302 and changed.url == reverse("dashboard")

    typed = opened | {
        "waiting_on_client_days": "91" if invalid_first else "90",
        "reason": "Cover the spring & autumn reviews",
    }
    refused = save(session, typed)
    assert refused.status_code == 200
    assert "no-store" in refused.headers["Cache-Control"]
    assert (
        b"Choose from 1 to 90 days." if invalid_first else b"were changed after you opened"
    ) in refused.content
    assert b"Now: waiting on the client too long after 1 day." in refused.content
    assert b"First review" in refused.content
    redrawn = SettingsInputs(refused).values
    assert redrawn == typed | {"expected_revision": "1"}
    assert list(events().values_list("actor_id", "reason", "before", "after")) == [
        (second.pk, "First review", {"waiting_on_client_days": 7}, {"waiting_on_client_days": 1})
    ]

    accepted = save(session, redrawn, waiting_on_client_days="90")
    assert accepted.status_code == 302 and accepted.url == reverse("dashboard")
    latest = events().last()
    assert (latest.actor_id, latest.reason) == (first.pk, typed["reason"])
    assert (latest.before, latest.after) == (
        {"waiting_on_client_days": 1},
        {"waiting_on_client_days": 90},
    )
    assert latest.object_id == "1" and latest.object_type == "core.dashboardsettings"
    assert latest.request_ref == accepted.headers["X-Request-ID"]
    assert events().count() == 2
    stored = DashboardSettings.objects.get()
    assert (stored.revision, stored.waiting_on_client_days) == (2, 90)


@pytest.mark.parametrize("account_change", ["lost role", "deactivated"])
def test_admin_losing_access_between_open_and_save_keeps_existing_record(staff, account_change):
    administrator = staff("elm", "admin")
    session, fields = open_settings(administrator)
    assert (
        save(session, fields, waiting_on_client_days="14", reason="First review").status_code == 302
    )
    edit = session.get(reverse("dashboard-settings"))
    before = DashboardSettings.objects.values().get()
    before_events = list(events().values())
    if account_change == "lost role":
        administrator.groups.remove(administrator.groups.get(name="admin"))
    else:
        administrator.is_active = False
        administrator.save(update_fields=["is_active"])

    response = save(
        session, SettingsInputs(edit).values, waiting_on_client_days="21", reason="Second review"
    )
    if account_change == "lost role":
        assert response.status_code == 403
    else:
        assert response.status_code == 302 and reverse("account_login") in response.url
    assert DashboardSettings.objects.values().get() == before
    assert list(events().values()) == before_events


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("previous_days", [None, 17], ids=["first-save", "existing-setting"])
def test_two_admin_forms_submitted_together_commit_one_change(staff, previous_days):
    people = [staff("hazel", "admin"), staff("aspen", "admin")]
    if previous_days is not None:
        dashboard_settings.save_settings(
            actor=people[0],
            waiting_on_client_days=previous_days,
            expected_revision=0,
            reason="Set the initial period",
        )
    opened = [open_settings(person) for person in people]
    days = [1, 90]
    reasons = ["Use the short period", "Use the long period"]
    start = Barrier(2)

    def submit(index):
        session, fields = opened[index]
        try:
            start.wait(timeout=15)
            return save(
                session, fields, waiting_on_client_days=str(days[index]), reason=reasons[index]
            )
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        submissions = [pool.submit(submit, i) for i in range(2)]
        responses = [submission.result(timeout=30) for submission in submissions]
    statuses = [response.status_code for response in responses]
    assert sorted(statuses) == [200, 302]
    winner = statuses.index(302)
    loser = statuses.index(200)
    assert responses[winner].url == reverse("dashboard")
    assert b"were changed after you opened" in responses[loser].content
    stored = DashboardSettings.objects.get()
    final_revision = 1 if previous_days is None else 2
    assert (stored.revision, stored.waiting_on_client_days) == (final_revision, days[winner])
    assert SettingsInputs(responses[loser]).values == {
        "expected_revision": str(final_revision),
        "waiting_on_client_days": str(days[loser]),
        "complaint_days": "5",
        "reason": reasons[loser],
    }
    assert reasons[winner].encode() in responses[loser].content
    assert events().count() == final_revision
    event = events().last()
    assert (event.actor_id, event.reason) == (people[winner].pk, reasons[winner])
    assert event.before == {"waiting_on_client_days": previous_days or 7}
    assert event.after == {"waiting_on_client_days": days[winner]}


def test_event_insert_failure_rolls_back_the_setting_and_revision(staff, monkeypatch):
    person = staff("rowan", "admin")
    dashboard_settings.save_settings(
        actor=person, waiting_on_client_days=14, expected_revision=0, reason="First review"
    )
    before = DashboardSettings.objects.values().get()
    before_events = list(events().values())

    def unavailable(**event):
        raise IntegrityError("Synthetic audit write failure")

    monkeypatch.setattr(dashboard_settings, "record_event", unavailable)
    with pytest.raises(IntegrityError, match="Synthetic audit write failure"):
        dashboard_settings.save_settings(
            actor=person, waiting_on_client_days=21, expected_revision=1, reason="Second review"
        )
    assert DashboardSettings.objects.values().get() == before
    assert list(events().values()) == before_events


@pytest.mark.parametrize(
    ("statement", "number"),
    [
        (
            "INSERT INTO core_dashboardsettings (id, waiting_on_client_days, revision, changed_at)"
            " VALUES (%s, 7, 0, CURRENT_TIMESTAMP)",
            2,
        ),
        ("UPDATE core_dashboardsettings SET waiting_on_client_days = %s WHERE id = 1", 0),
        ("UPDATE core_dashboardsettings SET waiting_on_client_days = %s WHERE id = 1", 91),
    ],
    ids=["second-row", "below-minimum", "above-maximum"],
)
def test_postgres_rejects_invalid_settings_directly(statement, number):
    DashboardSettings.objects.create(pk=1, waiting_on_client_days=90, revision=1)
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(statement, [number])
    assert list(
        DashboardSettings.objects.values_list("pk", "waiting_on_client_days", "revision")
    ) == [(1, 90, 1)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("redraw", [False, True], ids=["open", "invalid-post"])
def test_setting_revision_and_history_are_from_one_snapshot(staff, monkeypatch, redraw):
    reader = staff("linden", "admin")
    editor = staff("beech", "admin")
    dashboard_settings.save_settings(
        actor=editor, waiting_on_client_days=14, expected_revision=0, reason="First review"
    )
    session, fields = open_settings(reader)
    setting_was_read, change_committed = Event(), Event()
    current = dashboard_settings.current

    def pause_after_reading_value():
        row = current()
        setting_was_read.set()
        assert change_committed.wait(timeout=15)
        return row

    def read_form():
        try:
            if redraw:
                return save(session, fields, waiting_on_client_days="12", reason="")
            return session.get(reverse("dashboard-settings"))
        finally:
            connection.close()

    monkeypatch.setattr(dashboard_settings, "current", pause_after_reading_value)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(read_form)
        try:
            assert setting_was_read.wait(timeout=15)
            dashboard_settings.save_settings(
                actor=editor, waiting_on_client_days=30, expected_revision=1, reason="Second review"
            )
        finally:
            change_committed.set()
        drawn = reading.result(timeout=30)
    assert drawn.status_code == 200
    assert b"Now: waiting on the client too long after 14 days." in drawn.content
    assert b"First review" in drawn.content
    assert b"Second review" not in drawn.content
    assert SettingsInputs(drawn).values == {
        "expected_revision": "1",
        "waiting_on_client_days": "12" if redraw else "14",
        "complaint_days": "5",
        "reason": "",
    }
    fresh = session.get(reverse("dashboard-settings"))
    assert b"Second review" in fresh.content
    assert SettingsInputs(fresh).values["expected_revision"] == "2"
