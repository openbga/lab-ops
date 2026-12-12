"""PostgreSQL snapshot and laboratory date of a summary drawn through the ordinary HTTP view."""

import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from internal_audits import services, summary
from internal_audits import summary_views as summary_views
from internal_audits.tests.conftest import go, prepare_and_sign
from internal_audits.tests.test_programme_services import add, approve, write
from internal_audits.tests.test_services import classes as classes
from internal_audits.tests.test_services import start_audit
from nonconformance.seed import happened_at
from nonconformance.tests.test_review_round1 import in_second_connection

pytestmark = pytest.mark.django_db(transaction=True)
SUMMARY = reverse("internal_audits:summary")


def test_all_tables_keep_one_reading_through_a_signed_report(
    client, tech, classes, make_audit, sup, monkeypatch
):
    today = services.laboratory_today()
    earlier = timezone.now() - timedelta(days=5)
    with happened_at(earlier):
        programme = write(
            sup, period_from=today - timedelta(days=20), period_to=today + timedelta(days=20)
        )
        item = add(programme, sup, area="Custody desk", audits_due=1)
        approve(programme, sup)
        audit = start_audit(make_audit(items=[item]), sup)
        for statement, due in [
            ("First example", today - timedelta(days=3)),
            ("Second example", None),
        ]:
            finding = go(
                services.record_finding,
                sup,
                audit,
                statement=statement,
                finding_class="Observation",
                requirement="Desk procedure",
                evidence="Synthetic review note",
                respond_by=due,
                reason="Document the inspection evidence.",
            )
            if due:
                late = finding

    def sign_and_close():
        prepare_and_sign(sup, audit, summary="Synthetic review finished.")
        go(
            services.close_finding,
            sup,
            audit,
            finding=late,
            note="Response checked.",
            reason="The correction has been checked.",
        )

    original_months = summary._months
    isolation = []

    def months_then_commit(*args):
        months = original_months(*args)
        with connection.cursor() as cursor:
            cursor.execute("SHOW transaction_isolation")
            isolation.append(cursor.fetchone()[0])
        assert in_second_connection(sign_and_close)
        return months

    def tables(response):
        assert response.status_code == 200
        counts = response.context["counts"]
        (programme_row,) = counts["programmes"]
        states = dict(zip(summary.STATES, programme_row["totals"]["by_state"], strict=True))
        return (
            states["in_progress"],
            states["audited"],
            counts["month_totals"],
            counts["finding_totals"],
            [(r["label"], r["closed"], r["open"]) for r in counts["classes"]],
            [(r["label"], r["closed"], r["open"]) for r in counts["areas"]],
            [(r["label"], r["by_band"]) for r in counts["past"]],
            counts["past_totals"]["total"],
        )

    client.force_login(tech)
    with monkeypatch.context() as m:
        m.setattr(summary, "_months", months_then_commit)
        before = client.get(SUMMARY)
    after = client.get(SUMMARY)
    assert isolation == ["repeatable read"]
    assert tables(before) == (
        1,
        0,
        {"started": 1, "reported": 0, "from_programme": 0, "not_from_programme": 0},
        {"findings": 0, "closed": 0, "open": 0},
        [],
        [],
        [("Observation", [1, 0, 0])],
        1,
    )
    assert tables(after) == (
        0,
        1,
        {"started": 1, "reported": 1, "from_programme": 1, "not_from_programme": 0},
        {"findings": 2, "closed": 1, "open": 1},
        [("Observation", 1, 1)],
        [("Custody desk", 1, 1)],
        [],
        0,
    )

    def rendered_tables(response):
        return re.findall(rb'<table\b[^>]*aria-labelledby="([^"]+)"', response.content)

    programme_heading = f"programme-{programme.pk}-heading".encode()
    assert rendered_tables(before) == [
        programme_heading,
        b"laboratories-heading",
        b"months-heading",
        b"past-heading",
    ]
    assert rendered_tables(after) == [
        programme_heading,
        b"laboratories-heading",
        b"months-heading",
        b"classes-heading",
        b"areas-heading",
    ]


def test_reader_in_the_summary_is_the_account_in_its_reading(client, modules_on, tech, monkeypatch):
    original = summary_views.reading_account

    def name_before_read(request):
        assert request.user.first_name == ""
        assert in_second_connection(
            lambda: User.objects.filter(pk=tech.pk).update(first_name="Review technician")
        )
        return original(request)

    client.force_login(tech)
    monkeypatch.setattr(summary_views, "reading_account", name_before_read)
    response = client.get(SUMMARY)
    assert response.status_code == 200
    assert response.wsgi_request.user.first_name == "Review technician"
    assert b">Review technician<" in response.content


def test_laboratory_midnight_uses_the_date_of_the_record_snapshot(
    client, settings, modules_on, tech, sup, monkeypatch
):
    """A programme committed in June cannot be missing from a July reading of this period."""
    settings.TIME_ZONE = "America/New_York"
    before_midnight = datetime(2027, 7, 1, 3, 59, 59, tzinfo=UTC)
    now = before_midnight
    june, july = date(2027, 6, 30), date(2027, 7, 1)
    original = summary_views.reading_account

    def commit_then_cross_midnight(request):
        nonlocal now
        account = original(request)  # The account SELECT establishes the snapshot while it is June.
        assert in_second_connection(
            lambda: write(sup, period_from=june, period_to=july, title="June opening")
        )
        now = before_midnight + timedelta(seconds=2)
        return account

    def reading(response):
        assert response.status_code == 200
        counts = response.context["counts"]
        return counts["today"], [entry["programme"].title for entry in counts["programmes"]]

    with timezone.override(ZoneInfo("Asia/Tokyo")):
        monkeypatch.setattr(timezone, "now", lambda: now)
        client.force_login(tech)
        with monkeypatch.context() as m:
            m.setattr(summary_views, "reading_account", commit_then_cross_midnight)
            opened_in_june = reading(client.get(SUMMARY))
        assert reading(client.get(SUMMARY)) == (july, ["June opening"])
    assert opened_in_june == (june, []), f"Snapshot opened June 30; page used {opened_in_june!r}"
