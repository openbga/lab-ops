"""What administrators see in the Dashboard settings history, including its twentieth entry."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from html import unescape
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from core import dashboard_settings
from core.audit import record_event
from tests.test_review_my_work_round1_settings import SettingsInputs

pytestmark = pytest.mark.django_db


def write_change(admin, index):
    dashboard_settings.save_settings(
        actor=admin,
        waiting_on_client_days=8 + index,
        expected_revision=index,
        reason=f"Example review {index:02d}.",
    )


def settings_history(response):
    return re.search(
        r"<summary>Changes to the settings \((\d+)\)</summary>(.*?)</details>",
        response.text,
        re.DOTALL,
    )


@pytest.mark.parametrize("count", [0, 1, 20, 21])
@pytest.mark.parametrize("refused", [False, True], ids=["opened", "redrawn"])
def test_total_and_recent_changes_in_laboratory_time(client, staff, settings, count, refused):
    settings.TIME_ZONE = "America/St_Johns"
    laboratory = ZoneInfo(settings.TIME_ZONE)
    admin = staff("birch", "admin")
    client.force_login(admin)
    url = reverse("dashboard-settings")
    # Unrelated audit activity must appear in neither the list nor its total.
    with transaction.atomic():
        record_event(actor=admin, action="example.unrelated", obj=admin, reason="Other review")
    # Include a pair tied at the list boundary, both sides of laboratory midnight, and both
    # occurrences of 01:30 when the clocks go back. The other active zone has no such change.
    start = datetime(2026, 11, 1, 2, 29, tzinfo=UTC)
    minutes = [0, 0, 2, 91, 151, *range(152, 168)]
    expected = {}
    for index, minute in enumerate(minutes[:count]):
        when = start + timedelta(minutes=minute)
        with patch("django.utils.timezone.now", return_value=when):
            write_change(admin, index)
        expected[index] = when.astimezone(laboratory)

    with timezone.override("Asia/Tokyo"):
        if refused:
            response = client.post(
                url,
                {
                    "complaint_days": "5",
                    "waiting_on_client_days": "91",
                    "expected_revision": 0,
                    "reason": "Keep this",
                },
            )
        else:
            response = client.get(url)
        assert timezone.get_current_timezone_name() == "Asia/Tokyo"

    assert response.status_code == 200
    fields = SettingsInputs(response).values
    assert fields["expected_revision"] == str(count)
    if refused:
        assert fields["waiting_on_client_days"] == "91" and fields["reason"] == "Keep this"
        assert "Choose from 1 to 90 days." in response.text

    history = settings_history(response)
    if count == 0:
        assert history is None
        return
    assert history is not None and int(history[1]) == count
    body = history[2]
    rows = re.findall(r"<li\b[^>]*>(.*?)</li>", body, re.DOTALL)
    assert len(rows) == min(count, 20)
    assert "Other review" not in body
    note = "The 20 newest of 21 changes are listed."
    assert (note in body) == (count == 21)
    if count <= 20:
        assert "changes are listed" not in body

    shown = []
    for row in rows:
        readable = unescape(strip_tags(row))
        index = int(re.search(r"Example review (\d+)\.", readable)[1])
        shown.append(index)
        assert f"birch: {8 + index} days (was {7 + index} days)" in readable
        stamp = re.search(r'<time datetime="([^"]+)">([^<]+)</time>', row)
        assert stamp is not None
        assert stamp[1] == expected[index].isoformat()
        assert stamp[2] == expected[index].strftime("%Y-%m-%d %H:%M")

    assert len(set(shown)) == len(shown)
    # Newest means the recorded instant. Either entry at exactly the same instant can win
    # the final slot, but choosing again from the same records must keep its place.
    moments = [expected[index].astimezone(UTC) for index in shown]
    all_moments = sorted((when.astimezone(UTC) for when in expected.values()), reverse=True)
    assert moments == all_moments[:20]
    if count == 21:
        assert note in body.split("</ol>", 1)[1]
        assert settings_history(client.get(url))[2] == body


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("refused", [False, True], ids=["opened", "redrawn"])
def test_total_and_list_share_a_reading_at_the_history_limit(client, staff, monkeypatch, refused):
    admin = staff("ash", "admin")
    editor = staff("maple", "admin")
    for index in range(20):
        write_change(admin, index)
    client.force_login(admin)
    url = reverse("dashboard-settings")

    def add_twenty_first_change():
        try:
            write_change(editor, 20)
        finally:
            connection.close()

    count_changes = dashboard_settings.history_count

    def count_during_another_commit():
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(add_twenty_first_change).result(timeout=15)
        return count_changes()

    with monkeypatch.context() as during_request:
        during_request.setattr(dashboard_settings, "history_count", count_during_another_commit)
        if refused:
            response = client.post(
                url,
                {
                    "complaint_days": "5",
                    "waiting_on_client_days": "30",
                    "expected_revision": 0,
                    "reason": "My review",
                },
            )
        else:
            response = client.get(url)
    assert response.status_code == 200
    if refused:
        assert "were changed after you opened" in response.text
    old = settings_history(response)
    assert int(old[1]) == 20
    assert old[2].count("</li>") == 20 and "Example review 00." in old[2]
    assert "Example review 20." not in old[2] and "changes are listed" not in old[2]
    assert SettingsInputs(response).values["expected_revision"] == "20"

    current = client.get(url)
    latest = settings_history(current)
    assert int(latest[1]) == 21
    assert latest[2].count("</li>") == 20 and "Example review 20." in latest[2]
    assert "Example review 00." not in latest[2]
    assert "The 20 newest of 21 changes are listed." in latest[2]
    assert SettingsInputs(current).values["expected_revision"] == "21"
