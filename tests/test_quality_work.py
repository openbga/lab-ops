"""Quality work gates, linked counts and query budget across its optional modules."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.contrib.auth.models import Permission
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.roles import AUDIT_CAPABILITY, SOFTWARE_RELEASE_CAPABILITY, VALIDATION_PLAN_CAPABILITY
from core.models import AuditEvent, LabModule
from desk.story import happened_at
from documents.models import APPROVER_CAPABILITIES
from labeval import history, register
from labeval.tests.history_setup import args, released
from nonconformance import services
from nonconformance.models import Capa
from tests.test_dashboard import keys, row, switch_on
from tests.test_dashboard_rows import demonstration as demonstration

pytestmark = pytest.mark.django_db


def quality(client):
    return client.get(reverse("dashboard"), {"dashboard": "quality-work"})


def grant(user, capability):
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename=capability)
    )


@pytest.mark.parametrize("capability", [VALIDATION_PLAN_CAPABILITY, SOFTWARE_RELEASE_CAPABILITY])
def test_lab_eval_grant_opens_only_its_quality_row(client, staff, capability):
    reader = staff("software-approver", "technical")
    grant(reader, capability)
    client.force_login(reader)
    switch_on("documents", "internal_audits")
    assert quality(client).status_code == 404
    switch_on("labeval")
    page = quality(client)
    assert page.status_code == 200
    assert keys(page) == ["overdue-software-reviews"]
    assert row(page, "overdue-software-reviews").count == 0
    assert b'id="period-heading"' not in page.content
    reader.user_permissions.clear()
    assert quality(client).status_code == 404


def test_software_review_deadlines_and_ownership_match_the_linked_schedule(
    client, staff, settings, monkeypatch
):
    settings.TIME_ZONE = "America/New_York"
    supervisor = staff("software-supervisor", "supervisor")
    owner = staff("software-owner", "technical")
    monkeypatch.setattr("labeval.release.day_of", lambda moment: date(2026, 1, 15))
    system = released(supervisor)
    history.set_interval(**args(system), review_months=1, reason="Monthly review")
    system = register.change_owner(**args(system), owner=owner, reason="Assign to system owner")
    due = date(2026, 2, 15)
    assert history.review_due_on(system) == due

    def assert_row(page, key, count):
        counted = row(page, key)
        assert counted.count == count
        assert counted.oldest_at == (due if count else None)
        listed = client.get(counted.url)
        assert listed.status_code == 200
        assert list(listed.context["page_obj"]) == ([system] if count else [])
        return counted

    home = reverse("dashboard", query={"dashboard": "my-work"})
    client.force_login(owner)
    assert quality(client).status_code == 404
    # Due includes even the reviews beyond the native schedule's 30-day filter.
    for days in (31, 30, 0, -1):
        # 01:00 UTC the next day is still the current laboratory date in New York.
        next_day = due + timedelta(days=1 - days)
        with happened_at(datetime(next_day.year, next_day.month, next_day.day, 1, tzinfo=UTC)):
            page = client.get(home)
            counted = row(page, "due")
            assert (counted.count, counted.oldest_at) == (1, due)
            [part] = counted.parts
            assert part["count"] == int(days < 0)
            [review] = client.get(counted.url).context["items"]
            assert (review["kind"], review["identity"]) == ("software-review", str(system.pk))
            assert client.get(part["url"]).context["items"] == ([review] if days < 0 else [])

    client.force_login(supervisor)
    with happened_at(datetime(2026, 2, 16, 12, tzinfo=UTC)):
        assert row(client.get(home), "due").count == 0
        missed = assert_row(quality(client), "overdue-software-reviews", 1)
        assert missed.days_past_due == 1
        LabModule.objects.filter(key="labeval").update(is_enabled=False)
        assert quality(client).status_code == 404
        assert client.get(missed.url).status_code == 404
        client.force_login(owner)
        assert row(client.get(home), "due").count == 0
        assert client.get(counted.url).context["items"] == []


@pytest.mark.parametrize("capability", [AUDIT_CAPABILITY, *APPROVER_CAPABILITIES.values()])
def test_explicit_grant_or_supervisor_and_at_least_one_quality_module(client, staff, capability):
    reader = staff("reader", "technical")
    grant(reader, capability)
    client.force_login(reader)
    assert quality(client).status_code == 404
    switch_on("documents")
    page = quality(client)
    assert page.status_code == 200
    expected = {"overdue-reviews", "upcoming-reviews"}
    if capability != AUDIT_CAPABILITY:
        expected.add("approve-documents")
    assert set(keys(page)) == expected
    assert b'id="period-heading"' not in page.content
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    switch_on("internal_audits")
    page = quality(client)
    assert set(keys(page)) == {"my-audits", "overdue-findings"}
    assert reverse("internal_audits:summary").encode() in page.content
    assert reverse("nonconformance:summary").encode() not in page.content
    reader.user_permissions.clear()
    assert quality(client).status_code == 404


def test_demo_supervisor_and_approver_have_real_decisions_and_scoped_links(client, demonstration):
    client.force_login(demonstration["demo_supervisor"])
    page = quality(client)
    assert page.status_code == 200
    assert "approve-documents" not in keys(page)
    for key in (
        "unowned",
        "plan-approval",
        "verify",
        "extension",
        "trends",
        "recurrences",
        "my-audits",
    ):
        decision = row(page, key)
        assert decision.count and decision.oldest_at, key
        assert client.get(decision.url).context["page_obj"].paginator.count == decision.count
    plan = Capa.objects.get(status="plan_approval")
    sent = AuditEvent.objects.filter(
        object_type="nonconformance.capa", object_id=str(plan.pk), action="capa.plan_submitted"
    )
    assert sent.count() == 2
    assert row(page, "plan-approval").oldest_at == sent.latest("occurred_at").occurred_at
    assert row(page, "overdue-actions").days_past_due == 3
    assert row(page, "overdue-findings").days_past_due > 0
    assert row(page, "overdue-reviews").days_past_due > 0
    client.force_login(demonstration["demo_technical"])
    page = quality(client)
    assert row(page, "approve-documents").count == 1
    assert row(page, "verify").count == 0
    assert row(page, "recurrences").params == {"show": "mine"}
    assert not set(keys(page)).intersection({"unowned", "plan-approval", "extension", "trends"})


def test_all_quality_modules_counted_without_per_record_queries(client, demonstration):
    reader = demonstration["demo_supervisor"]
    grant(reader, "approve_procedures")
    client.force_login(reader)
    assert quality(client).status_code == 200
    with CaptureQueriesContext(connection) as queries:
        page = quality(client)
    assert len(page.context["queues"]) == 14
    assert not [r.row.key for r in page.context["queues"] if r.failed]
    # Includes the shell, scope reads and a savepoint per queue.
    assert len(queries) <= 98
    for i in range(26):
        services.raise_nonconformance(
            actor=reader,
            title=f"Example {i}",
            description="A record awaiting assignment.",
            source="internal",
            severity="minor",
            area="Testing",
        )
    with CaptureQueriesContext(connection) as larger:
        more = quality(client)
    assert len(larger) == len(queries)
    assert row(more, "unowned").count == row(page, "unowned").count + 26
