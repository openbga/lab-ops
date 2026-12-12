"""All four kinds of dated quality work use the moment printed on the same dashboard."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from attachments.inspection import inspect_bytes
from core import dashboards
from documents.tests.conftest import PDF, grant
from documents.tests.test_reading_requests import assign, release
from documents.tests.test_reviews import new_document
from internal_audits.tests.test_findings_mine_overdue import start_audit as start_audit
from internal_audits.tests.test_pages import record
from nonconformance import capa_services, services
from nonconformance.models import CapaAction, CorrectiveAction


@pytest.mark.django_db
def test_midnight_after_counted_at_does_not_advance_any_quality_dates(
    client, start_audit, sup, aud, team, docs_on, settings, monkeypatch
):
    settings.TIME_ZONE = "America/New_York"
    before = datetime(2026, 12, 11, 4, 59, 59, tzinfo=UTC)
    after = before + timedelta(seconds=2)
    day = date(2026, 12, 10)
    moment = before
    monkeypatch.setattr(timezone, "now", lambda: moment)
    audit = start_audit(auditors=[aud], planned_from=day, planned_to=day)
    record(audit, sup, respond_by=day)

    document = new_document(sup, team)
    assign(sup, document, person=sup)
    approver = grant(aud, "approve_procedures")
    release(
        sup,
        approver,
        document,
        inspect_bytes("procedure.pdf", PDF),
        "First",
        day,
        effective=day + timedelta(days=1),
    )
    nc = services.raise_nonconformance(
        actor=sup, title="Receiving", description="Dock check.", source="internal", severity="minor"
    )
    CorrectiveAction.objects.create(
        nonconformance=nc, description="Review check", assignee=sup, due_on=day, created_by=sup
    )
    plan = capa_services.raise_capa(
        actor=sup, title="Inspection plan", problem="Dock checks missed.", origin="trend"
    )
    CapaAction.objects.create(
        capa=plan,
        description="Verify dock",
        owner=sup,
        kind="corrective",
        due_on=day,
        done_when="Recorded.",
        state="open",
        approved_in=1,
        created_by=sup,
    )

    read = dashboards.read

    def read_at_start(*args, **kwargs):
        nonlocal moment
        reading = read(*args, **kwargs)
        moment = after
        return reading

    monkeypatch.setattr(dashboards, "read", read_at_start)
    with timezone.override("Asia/Tokyo"):
        client.force_login(sup)
        for counted_at, total, late in [(before, 3, 0), (after, 4, 3)]:
            response = client.get(reverse("dashboard"), {"dashboard": "my-work"})
            assert response.status_code == 200
            assert response.context["counted_at"] == counted_at
            due = next(item for item in response.context["queues"] if item.row.key == "due")
            # Both actions and the finding are due today. At midnight they become
            # overdue and the newly effective document is ready to read.
            assert (due.count, due.oldest_at, due.parts[0]["count"]) == (total, day, late)

        listed = client.get(due.url).context["items"]
        assert {item["kind"]: item["deadline"] for item in listed} == {
            "corrective-action": day,
            "capa-action": day,
            "finding-response": day,
            "document-reading": day + timedelta(days=1),
        }
