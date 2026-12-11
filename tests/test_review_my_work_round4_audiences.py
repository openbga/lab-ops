"""A refused audience query affects only its declaration for the current page reading."""

from dataclasses import replace
from xml.etree import ElementTree

import pytest
from django.contrib.auth import SESSION_KEY
from django.db import connection
from django.urls import reverse

from clients.models import Client
from core import dashboards
from core.modules import MODULES
from tests.test_dashboard import switch_on
from tests.test_dashboard_rows import make_tickets
from tests.test_review_my_work_round3_audiences import with_unavailable_row

pytestmark = pytest.mark.django_db(transaction=True)

SAMPLE = "Example audience organization"


def definitions(response):
    body = response.text.split('<dl class="vr-dashboard-definitions">', 1)[1]
    entries = ElementTree.fromstring("<dl>" + body.split("</dl>", 1)[0] + "</dl>")
    return [(entry.findtext("dt"), "".join(entry.find("dd").itertext())) for entry in entries]


def counts(response):
    return {item.row.key: item.count for item in response.context["queues"]}


def valid_lookup():
    return Client.objects.filter(name=SAMPLE).exists()


def invalid_lookup():
    with connection.cursor() as cursor:
        cursor.execute("SELECT CAST(%s AS integer)", [SAMPLE])
        return bool(cursor.fetchone()[0])


@pytest.mark.parametrize(
    "lookup", [valid_lookup, invalid_lookup], ids=["valid-read", "invalid-read"]
)
@pytest.mark.parametrize(
    "location", ["my-open", "complaints-undecided", "waiting-on-client", "dashboard"]
)
def test_audience_query_is_refused_and_later_counts_and_session_survive(
    client, staff, monkeypatch, caplog, lookup, location
):
    switch_on(*MODULES)
    user = staff("example-dashboard-reader", "admin")
    client.force_login(user)
    Client.objects.create(name=SAMPLE)
    make_tickets(user, 1)
    path = reverse("dashboard", query={"dashboard": "my-work"})
    board = dashboards.MY_WORK
    baseline = client.get(path)
    assert baseline.status_code == 200
    expected_counts = counts(baseline)
    expected_definitions = definitions(baseline)
    assert expected_counts["unassigned"] == expected_counts["no-contact"] == 1
    assert len(expected_counts) == len(expected_definitions) == len(board.rows())
    assert all(count is not None for count in expected_counts.values())
    session_key = client.session.session_key

    dispatched = []

    def record_dispatch(execute, sql, params, many, context):
        dispatched.append(sql)
        return execute(sql, params, many, context)

    # The observer sees a database read outside the audience, on this same connection.
    with connection.execute_wrapper(record_dispatch):
        assert valid_lookup()
    assert len(dispatched) == 1
    dispatched.clear()

    def querying_audience(reading):
        with connection.execute_wrapper(record_dispatch):
            return lookup()

    if location == "dashboard":
        key = "example-second-board"
        boards = (replace(board, key=key, audience=querying_audience), board)
    else:
        key = location
        boards = (with_unavailable_row(board, key, querying_audience),)
        label = next(row.label for row in board.rows() if row.key == key)
        del expected_counts[key]
        expected_definitions = [pair for pair in expected_definitions if pair[0] != label]

    with monkeypatch.context() as patch:
        patch.setattr(dashboards, "DASHBOARDS", boards)
        for count in (1, 2):
            if count == 2:
                Client.objects.create(name="Example second organization")
            caplog.clear()
            page = client.get(path)
            assert page.status_code == 200
            assert client.session.session_key == session_key
            assert client.session[SESSION_KEY] == str(user.pk)
            assert page.context["board"].key == board.key
            assert page.context["tabs"] == []
            assert f'data-row="{key}"' not in page.text
            expected_counts["no-contact"] = count
            assert counts(page) == expected_counts
            assert definitions(page) == expected_definitions
            assert dispatched == []
            warnings = [r for r in caplog.records if r.name == "core.dashboards"]
            assert [r.getMessage() for r in warnings] == [
                f"Dashboard audience of {key} could not be decided (AudienceQueried)"
            ]
            assert warnings[0].exc_info is None and SAMPLE not in caplog.text

    caplog.clear()
    restored = client.get(path)
    assert restored.status_code == 200
    assert definitions(restored) == definitions(baseline)
    assert counts(restored) == {**counts(baseline), "no-contact": 2}
    assert not [r for r in caplog.records if r.name == "core.dashboards"]
