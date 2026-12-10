"""Failure isolation on the real page, at each callback in a row declaration."""

from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest
from django.db import connection
from django.urls import reverse

from core import dashboards

pytestmark = pytest.mark.django_db(transaction=True)


def replace_first_row(monkeypatch, changed):
    board = dashboards.MY_WORK
    work, risk = board.sections
    work = replace(work, rows=(changed, *work.rows[1:]))
    monkeypatch.setattr(dashboards, "DASHBOARDS", (replace(board, sections=(work, risk)),))


@pytest.mark.parametrize(
    "callback", ["params", "definition", "note", "condition", "oldest", "query"]
)
def test_a_failing_calculation_preserves_the_other_rows_and_the_known_link(
    client, staff, monkeypatch, caplog, callback
):
    reader = staff("review-callback-reader", "technical")
    client.force_login(reader)
    marker = "example row calculation"

    def unavailable(reading):
        with connection.cursor() as cursor:
            cursor.execute("SELECT CAST(%s AS integer)", [marker])

    first = dashboards.MY_OPEN
    if callback == "condition":
        part, other = first.parts
        changed = replace(first, parts=(replace(part, condition=unavailable), other))
    else:
        changed = replace(first, **{callback: unavailable})

    with monkeypatch.context() as patch:
        replace_first_row(patch, changed)
        result = client.get(reverse("dashboard"))
    assert result.status_code == 200
    failed, *siblings = result.context["queues"]
    assert failed.row.key == first.key and failed.failed
    assert failed.oldest_at is None and failed.parts == []
    assert len(siblings) >= 4 and all(row.count == 0 for row in siblings)
    assert not result.context["queues_clear"]
    assert (
        "Could not be counted" in result.text
        and "It could not be counted this time." in result.text
    )
    link = urlsplit(failed.url)
    assert link.path == reverse("desk:request-list")
    expected_filters = {} if callback == "params" else {"view": ["my-open"]}
    assert parse_qs(link.query) == expected_filters
    assert client.get(failed.url).status_code == 200
    [warning] = [record for record in caplog.records if record.name == "core.dashboards"]
    assert warning.args == (first.key, "DataError")
    assert warning.exc_info is None
    assert marker not in caplog.text and marker not in result.text
    retry = client.get(reverse("dashboard"))
    assert retry.context["queues_clear"]


def test_an_unavailable_row_audience_keeps_independent_rows_usable(client, staff, monkeypatch):
    client.force_login(staff("review-audience-reader", "technical"))

    def unavailable(reading):
        raise ValueError("Example audience evaluation failed")

    replace_first_row(monkeypatch, replace(dashboards.MY_OPEN, audience=unavailable))
    client.raise_request_exception = False
    response = client.get(reverse("dashboard"))
    # No assumption about whether the failed row may be shown. Its siblings have known audiences.
    assert response.status_code == 200
    remaining = {row.row.key: row.count for row in response.context["queues"]}
    assert remaining["unassigned"] == remaining["waiting-on-client"] == 0
