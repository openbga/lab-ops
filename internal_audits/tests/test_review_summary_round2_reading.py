"""Request-wide consistency of the date, module switches, reader and audit tables."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth.models import Group
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from core import modules
from core.models import AuditEvent, UserPreference
from internal_audits import services, summary, summary_views
from internal_audits.tests.test_pages import record
from internal_audits.tests.test_programme_services import write
from internal_audits.tests.test_review_summary_round1_counts import configure_classes
from internal_audits.tests.test_services import sign, start_audit
from nonconformance.seed import happened_at
from nonconformance.tests.test_review_round1 import in_second_connection

pytestmark = pytest.mark.django_db(transaction=True)
URL = reverse("internal_audits:summary")
DAY = timedelta(days=1)


@pytest.mark.parametrize("end", [date(2027, 12, 31), date(2028, 2, 29)], ids=["year", "leap-month"])
def test_date_precedes_the_snapshot_and_governs_each_section(
    client, settings, make_audit, sup, tech, monkeypatch, end
):
    settings.TIME_ZONE = "America/New_York"
    zone = ZoneInfo(settings.TIME_ZONE)
    midnight = datetime.combine(end + DAY, time.min, zone)
    now = midnight - timedelta(seconds=1)
    with happened_at(now - DAY):
        configure_classes(sup, "Observation")
        audit = start_audit(make_audit(), sup)
        record(audit, sup, respond_by=end)
        sign(audit, sup)
        old = write(sup, title="Opens on the last day", period_from=end, period_to=end)
        new = write(sup, title="Opens next month", period_from=end + DAY, period_to=end + DAY)
    date_reads = []
    original_day = services.laboratory_today

    def day_then_midnight():
        nonlocal now
        chosen = original_day()
        date_reads.append((chosen, connection.in_atomic_block))
        now = midnight + timedelta(seconds=1)
        return chosen

    # Commit an overlapping programme at the boundary, before PostgreSQL's first
    # snapshot query. A reading opened later must include it, using the date already chosen.
    original_reader = summary_views.reading_account

    def commit_before_reader(request):
        assert in_second_connection(
            lambda: write(
                sup, title="Committed at the boundary", period_from=end, period_to=end + DAY
            )
        )
        return original_reader(request)

    with timezone.override("Asia/Tokyo"):
        monkeypatch.setattr(timezone, "now", lambda: now)
        client.force_login(tech)
        with monkeypatch.context() as m:
            m.setattr(services, "laboratory_today", day_then_midnight)
            m.setattr(summary_views, "reading_account", commit_before_reader)
            first = client.get(URL)
        # Rendering the first top bar also timestamps the release-note preference. That
        # later clock read belongs to the preference and must not advance any summary count.
        mark = UserPreference.objects.get(user=tech, key="whats_new.seen")
        assert timezone.localdate(mark.updated_at, zone) == end + DAY
        reload = client.get(URL)
    assert first.status_code == reload.status_code == 200
    assert date_reads == [(end, False)]
    for response, today, expected_names, overdue in (
        (first, end, {old.title, "Committed at the boundary"}, 0),
        (reload, end + DAY, {old.title, new.title, "Committed at the boundary"}, 1),
    ):
        counts = response.context["counts"]
        assert counts["today"] == today
        assert counts["months"][0]["month"] == today.replace(day=1)
        assert len(counts["months"]) == 12 and counts["first"] == counts["months"][-1]["month"]
        assert {r["programme"].title for r in counts["programmes"]} == expected_names
        assert counts["past_totals"]["by_band"] == [overdue, 0, 0]
        assert counts["unplanned"] == {"findings": 1, "closed": 0, "open": 1}
        assert today.strftime("%B %Y").encode() in response.content


def test_menu_and_sidebar_show_the_roles_of_the_same_reading(client, modules_on, tech, monkeypatch):
    account_manager = Group.objects.get_or_create(name="account_manager")[0]
    original_counts = summary.counts

    def counts_then_add_role(**kwargs):
        counts = original_counts(**kwargs)
        assert in_second_connection(lambda: tech.groups.add(account_manager))
        return counts

    def role_shown(response):
        assert response.status_code == 200
        menu = response.content.split(b'class="vr-user-roles">', 1)[1].split(b"</span>", 1)[0]
        import_link = f'href="{reverse("dataimport:index")}"'.encode()
        return b"Account manager" in menu, import_link in response.content

    client.force_login(tech)
    with monkeypatch.context() as m:
        m.setattr(summary, "counts", counts_then_add_role)
        current = client.get(URL)
    assert role_shown(client.get(URL)) == (True, True)
    shown = role_shown(current)
    assert shown == (False, False), (
        f"Account manager in account menu, Spreadsheet import in sidebar: {shown}"
    )


def test_shell_and_tables_keep_the_request_reading_of_optional_modules(
    client, modules_on, admin, tech, monkeypatch
):
    original = summary.counts

    def counts_then_change_other_module(**kwargs):
        counts = original(**kwargs)
        assert in_second_connection(
            lambda: modules.set_enabled(
                actor=admin,
                key="nonconformance",
                enabled=False,
                expected_revision=1,
                reason="Pause the synthetic quality records.",
            )
        )
        return counts

    switch_queries = []

    def observe(execute, sql, params, many, context):
        if "core_labmodule" in sql and sql.lstrip().upper().startswith("SELECT"):
            switch_queries.append(sql)
        return execute(sql, params, many, context)

    client.force_login(tech)
    with monkeypatch.context() as m, connection.execute_wrapper(observe):
        m.setattr(summary, "counts", counts_then_change_other_module)
        current = client.get(URL)
    later = client.get(URL)
    assert current.status_code == later.status_code == 200
    quality_link = f'href="{reverse("nonconformance:list")}"'.encode()
    assert quality_link in current.content and quality_link not in later.content
    assert len(switch_queries) == 1, switch_queries


def test_summary_preserves_an_existing_release_note_mark(client, modules_on, tech):
    client.force_login(tech)
    assert client.get(URL).status_code == 200
    prefs = UserPreference.objects.filter(user=tech).order_by("pk")
    first = list(prefs.values())
    assert len(first) == 1 and first[0]["key"] == "whats_new.seen"
    events = list(AuditEvent.objects.values_list("pk", flat=True))
    for method in [client.head, client.get]:
        assert method(URL).status_code == 200
        assert list(prefs.values()) == first
        assert list(AuditEvent.objects.values_list("pk", flat=True)) == events
