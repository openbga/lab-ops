"""Export day boundaries, deployment time zones and CSV text round-tripping."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from threading import Event
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse
from django.utils import timezone

from documents import services, views
from teams.models import Team

from .test_concurrency import in_thread
from .test_master_list_round1_resolution import csv_rows
from .test_review_reviews_round2_period import EVENING, MORNING, before_midnight
from .test_review_reviews_round2_period import replacement as replacement
from .test_reviews import approve, at, fresh, in_effect, new_document, schedule, submit, upload
from .test_reviews_round1_resolution import browser

pytestmark = pytest.mark.django_db


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first_before_midnight", [True, False], ids=["forward", "backward"])
def test_two_export_readings_across_midnight_keep_their_own_day_and_file_time(
    replacement, lead, director, team, pdf, monkeypatch, first_before_midnight
):
    replacing, earlier_version, later_version = replacement
    with at(EVENING):
        retiring = new_document(lead, team, "END-001")
        in_effect(lead, director, retiring, pdf, day=EVENING)
        services.retire_document(
            actor=lead,
            document=retiring,
            retired_on=MORNING,
            reason="Example retired.",
            expected_revision=fresh(retiring).revision,
        )
        starting = new_document(lead, team, "START-001")
        incoming = upload(lead, starting, pdf)
        submit(lead, starting, incoming)
        approve(director, starting, incoming)
        schedule(lead, starting, incoming, MORNING)

    before = before_midnight()
    after = before + timedelta(seconds=4)
    first, second = (before, after) if first_before_midnight else (after, before)
    with at(first):
        browser1, browser2 = browser(lead), browser(lead)
    clock = ContextVar("test_export_clock", default=second)
    first_reader = Event()
    release = Event()
    read = views.reading_account

    def read_account(request):
        account = read(request)
        if request.headers.get("X-Test-First-Reader"):
            first_reader.set()
            assert release.wait(timeout=15)
            clock.set(second)
        return account

    def export1():
        clock.set(first)
        with timezone.override("Pacific/Kiritimati"):
            return browser1.get(
                reverse("documents:master-list"), {"show": "every"}, HTTP_X_TEST_FIRST_READER="1"
            )

    monkeypatch.setattr(timezone, "now", clock.get)
    monkeypatch.setattr(views, "reading_account", read_account)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(in_thread(export1))
        try:
            assert first_reader.wait(timeout=15)
            with timezone.override("Pacific/Honolulu"):
                other = browser2.get(reverse("documents:master-list"), {"show": "every"})
        finally:
            release.set()
        original = pending.result(timeout=15)

    for stamp, response in ((first, original), (second, other)):
        assert response["Content-Disposition"] == (
            f'attachment; filename="documents-master-list-{stamp:%Y%m%d-%H%M%S}.csv"'
        )
        rows = {row["Number"]: row for row in csv_rows(response)}
        evening = stamp.date() == EVENING
        replaced = rows[replacing.number]
        selected = earlier_version if evening else fresh(later_version)
        assert replaced["Version in effect"] == selected.label
        assert (
            replaced["Next review"] == services.add_months(selected.effective_from, 1).isoformat()
        )
        assert rows[retiring.number]["Status"] == ("Effective" if evening else "Retired")
        assert rows[starting.number]["Status"] == (
            "No version in effect" if evening else "Effective"
        )
        assert bool(rows[retiring.number]["Approved on"]) is evening
        assert bool(rows[starting.number]["Approved on"]) is not evening


@pytest.mark.parametrize(
    ("lab", "active", "instant", "day"),
    [
        ("Asia/Kathmandu", "Pacific/Honolulu", "2027-03-31T18:15:01", "2027-04-01"),
        ("America/St_Johns", "Asia/Tokyo", "2027-04-01T02:29:59", "2027-03-31"),
        ("Etc/GMT+10", "Pacific/Kiritimati", "2027-04-01T09:59:59", "2027-03-31"),
        ("America/New_York", "Asia/Tokyo", "2027-11-07T05:30:00", "2027-11-07"),
        ("America/New_York", "Asia/Tokyo", "2027-11-07T06:30:00", "2027-11-07"),
    ],
)
def test_approval_day_and_machine_readable_date_use_the_lab_zone(
    module_on, lead, director, team, pdf, settings, lab, active, instant, day
):
    settings.TIME_ZONE = lab
    moment = datetime.fromisoformat(instant).replace(tzinfo=UTC)
    expected = moment.astimezone(ZoneInfo(lab)).date()
    assert expected.isoformat() == day
    with at(moment), timezone.override(active):
        document = new_document(lead, team)
        version = upload(lead, document, pdf)
        submit(lead, document, version)
        approve(director, document, version)
        schedule(lead, document, version, expected)
        session = browser(lead)
        listing = session.get(reverse("documents:list"))
        (record,) = listing.context["page_obj"]
        assert record.current_approved_on == expected
        assert (
            f'<time class="vr-muted small" datetime="{day}">{day}</time>'
            in listing.content.decode()
        )
        (row,) = csv_rows(session.get(listing.context["export_url"]))
        assert row["Approved on"] == row["Effective from"] == day


@pytest.mark.parametrize(
    "prefix",
    [
        pytest.param("\u00a0\t", id="nonbreaking-space-tab"),
        pytest.param("\u2003\n", id="em-space-lf"),
        pytest.param(" \u00a0\r", id="mixed-space-cr"),
    ],
)
def test_documented_whitespace_before_a_control_character_in_a_team_name(
    module_on, lead, team, prefix
):
    team.name = prefix + "Example filing"
    team.save(update_fields=["name"])
    new_document(lead, team)
    (row,) = csv_rows(browser(lead).get(reverse("documents:master-list")))
    assert row["Owner team"] == "'" + team.name


def test_csv_round_trips_punctuation_and_protects_only_at_the_start(module_on, lead):
    names = [
        'Filing, "examples"\ncontinued',
        "'Already marked",
        "\tTabbed heading",
        "  \r\nExample heading",
        "\u2003＋Sample",
        "A+B",
        "\u00a0Ordinary name",
    ]
    expected = {}
    for index, name in enumerate(names):
        team = Team.objects.create(slug=f"filing-{index}", name=name)
        document = new_document(lead, team, number=f"R-{index}")
        expected[document.number] = "'" + name if index in (2, 3, 4) else name
    rows = csv_rows(browser(lead).get(reverse("documents:master-list")))
    assert {row["Number"]: row["Owner team"] for row in rows} == expected
