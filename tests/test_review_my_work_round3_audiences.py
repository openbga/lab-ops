"""An undecidable audience is omitted. Other dashboards, rows and definitions still work.

Adapted to round 3's resolution in one place: an audience is decided from the page's reading
alone, so a check that queries is refused before its statement reaches the database
(core.dashboards.AudienceQueried). The database-error case below therefore logs that class, not
the DataError its statement would have raised, and the rows after it keep their counts."""

import re
from dataclasses import replace
from xml.etree import ElementTree

import pytest
from django.db import connection
from django.urls import reverse

from clients.models import Client
from core import dashboards
from core.modules import MODULES
from tests.test_dashboard import switch_on

pytestmark = pytest.mark.django_db(transaction=True)
MARKER = "example audience diagnostic"


def python_failure(reading):
    raise ValueError(MARKER)


def database_failure(reading):
    with connection.cursor() as cursor:
        cursor.execute("SELECT CAST(%s AS integer)", [MARKER])


def with_unavailable_row(board, key, check):
    sections = []
    for section in board.sections:
        rows = tuple(
            replace(row, audience=check) if row.key == key else row for row in section.rows
        )
        sections.append(replace(section, rows=rows))
    return replace(board, sections=tuple(sections))


def check_warning(caplog, key, error):
    warnings = [record for record in caplog.records if record.name == "core.dashboards"]
    assert [record.args for record in warnings] == [(key, error)]
    assert warnings[0].exc_info is None and MARKER not in caplog.text


@pytest.fixture
def administrator(client, staff):
    switch_on(*MODULES)
    Client.objects.create(name="Example head office")
    client.force_login(staff("audience-reader", "admin"))
    return client


@pytest.mark.parametrize("key", [row.key for row in dashboards.MY_WORK.rows()])
def test_undecidable_row_is_absent_from_links_and_definitions_at_every_position(
    administrator, monkeypatch, caplog, key
):
    board = dashboards.MY_WORK
    changed = with_unavailable_row(board, key, python_failure)
    monkeypatch.setattr(dashboards, "DASHBOARDS", (changed,))
    response = administrator.get(reverse("dashboard"))
    assert response.status_code == 200
    expected = [row for row in board.rows() if row.key != key]
    assert re.findall(r'data-row="([^"]+)"', response.text) == [row.key for row in expected]
    definitions = response.text.split('<dl class="vr-dashboard-definitions">', 1)[1]
    facts = ElementTree.fromstring("<dl>" + definitions.split("</dl>", 1)[0] + "</dl>")
    assert [fact.findtext("dt") for fact in facts] == [row.label for row in expected]
    assert [item.count for item in response.context["queues"]] == [
        int(row.key == "no-contact") for row in expected
    ]
    assert MARKER not in response.text
    check_warning(caplog, key, "ValueError")


@pytest.mark.parametrize("keep_alternatives", [False, True], ids=["no-alternative", "alternatives"])
def test_unknown_dashboard_audience_is_omitted_from_selection_and_tabs(
    administrator, monkeypatch, caplog, keep_alternatives
):
    board = dashboards.MY_WORK
    unavailable = replace(board, audience=python_failure, lands_for=("admin",))
    alternatives = (
        (
            replace(board, key="example-other", title="Other dashboard"),
            replace(board, key="example-landing", title="Example dashboard", lands_for=("admin",)),
        )
        if keep_alternatives
        else ()
    )
    monkeypatch.setattr(dashboards, "DASHBOARDS", (unavailable, *alternatives))
    path = reverse("dashboard")
    for params in ({"dashboard": board.key}, {}):
        caplog.clear()
        response = administrator.get(path, params)
        if keep_alternatives and not params:
            assert response.status_code == 200
            assert response.context["board"].key == "example-landing"
            assert [(tab["label"], tab["current"]) for tab in response.context["tabs"]] == [
                ("Other dashboard", False),
                ("Example dashboard", True),
            ]
            assert any(row.count == 1 for row in response.context["queues"])
        else:
            assert response.status_code == 404
        assert MARKER not in response.text
        check_warning(caplog, board.key, "ValueError")


@pytest.mark.parametrize("failure_at", ["row", "dashboard"])
def test_database_error_in_audience_preserves_the_remaining_counts(
    administrator, monkeypatch, caplog, failure_at
):
    board = dashboards.MY_WORK
    if failure_at == "row":
        failed_key = dashboards.MY_OPEN.key
        declarations = (with_unavailable_row(board, failed_key, database_failure),)
    else:
        failed_key = "example-unavailable"
        declarations = (replace(board, key=failed_key, audience=database_failure), board)
    monkeypatch.setattr(dashboards, "DASHBOARDS", declarations)
    administrator.raise_request_exception = False
    response = administrator.get(reverse("dashboard"))
    assert response.status_code == 200
    counts = {item.row.key: item.count for item in response.context["queues"]}
    if failure_at == "row":
        assert failed_key not in counts
    else:
        assert response.context["board"].key == board.key
    assert counts["no-contact"] == 1, (
        f"Unaffected organization count after audience failure: {counts['no-contact']}"
    )
    assert all(value is not None for value in counts.values())
    check_warning(caplog, failed_key, "AudienceQueried")
