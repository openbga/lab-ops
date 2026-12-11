"""Quality work gates, linked counts and query budget across all three optional modules."""

import pytest
from django.contrib.auth.models import Permission
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.roles import AUDIT_CAPABILITY
from core.models import AuditEvent, LabModule
from documents.models import APPROVER_CAPABILITIES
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
    assert len(page.context["queues"]) == 13
    assert not [r.row.key for r in page.context["queues"] if r.failed]
    # Measured at 91, including the shell, scope reads and a savepoint per queue.
    assert len(queries) <= 93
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
