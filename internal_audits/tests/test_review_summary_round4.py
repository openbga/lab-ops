"""Confirm the programme window and preference timing described in round four."""

from datetime import UTC, date, datetime

import pytest
from django.db import connection
from django.urls import reverse

from core import preferences
from core.models import UserPreference
from internal_audits import summary_views
from internal_audits.tests.test_programme_services import write
from nonconformance.seed import happened_at

URL = reverse("internal_audits:summary")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("method", ["get", "head"])
def test_layout_preferences_are_read_before_the_summary(
    client, rf, modules_on, tech, monkeypatch, method
):
    writer = rf.post("/")
    writer.user = tech
    preferences.save(writer, "nav.collapsed", True)
    client.force_login(tech)
    assert client.get(URL).status_code == 200  # Establish the first-visit marker.

    phase = "before view"
    reads = []
    laboratory_today = summary_views.services.laboratory_today
    render = summary_views.render

    def enter_view():
        nonlocal phase
        phase = "view"
        return laboratory_today()

    def render_page(*args, **kwargs):
        nonlocal phase
        phase = "render"
        response = render(*args, **kwargs)
        assert b'class="vr-shell vr-nav-collapsed"' in response.content
        return response

    def capture(execute, sql, params, many, context):
        if sql.startswith("SELECT") and UserPreference._meta.db_table in sql:
            reads.append(phase)
        return execute(sql, params, many, context)

    monkeypatch.setattr(summary_views.services, "laboratory_today", enter_view)
    monkeypatch.setattr(summary_views, "render", render_page)
    with connection.execute_wrapper(capture):
        response = getattr(client, method)(URL)
    assert response.status_code == 200
    # Adapted after round 4: the view's comment now says layout preferences are read as on every
    # page (core.preferences), not by its reading. A GET reads them before the view; the
    # preference middleware skips HEAD, whose page reads them while it is drawn.
    assert reads == (["before view"] if method == "get" else ["render"])


@pytest.mark.django_db
def test_programmes_include_both_boundary_days(client, modules_on, sup, tech):
    with happened_at(datetime(2028, 2, 29, 12, tzinfo=UTC)):
        spans = [
            (date(2027, 2, 27), date(2027, 2, 28)),
            (date(2027, 2, 28), date(2027, 3, 1)),
            (date(2027, 1, 1), date(2028, 4, 1)),
            (date(2028, 2, 29), date(2028, 3, 1)),
            (date(2028, 3, 1), date(2028, 3, 2)),
        ]
        programmes = [write(sup, period_from=start, period_to=end) for start, end in spans]
        client.force_login(tech)
        response = client.get(URL)
    assert response.status_code == 200
    counts = response.context["counts"]
    assert counts["first"] == date(2027, 3, 1)
    assert {row["programme"].pk for row in counts["programmes"]} == {
        programme.pk for programme in programmes[1:4]
    }
