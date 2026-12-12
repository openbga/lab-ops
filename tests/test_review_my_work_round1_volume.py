"""Exercise the My work query budget with multiple pages of work in several modules."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from approvals.tests.test_runtime import step
from attachments.inspection import inspect_bytes
from clients.models import Client
from core.models import LabModule
from core.modules import MODULES
from desk.models import ContactDirection, Status
from desk.tests.test_contract import new_request
from desk.tests.test_my_work_filters import contact, move
from desk.tests.test_restricted_and_complaints import decide
from documents.tests.conftest import PDF, grant
from documents.tests.test_reading_requests import assign, release
from documents.tests.test_reviews import at, new_document
from internal_audits import services as audits
from internal_audits.tests.conftest import PLAN, go
from internal_audits.tests.test_pages import record
from nonconformance import capa_services
from nonconformance import services as nonconformance
from request_forms.models import RequestTemplate
from request_forms.tests.test_values import staff_raise
from taxonomy.models import RequestCategory
from teams.models import TeamMembership, ensure_default_team
from tests.test_dashboard_rows import PAGE_QUERY_BOUND
from ticket_tasks import services as tasks

RECORDS = 26


def fill_desk(reader, supervisor, team, clinic, then):
    group = RequestCategory.objects.create(name="Service", key="service")
    complaint = RequestCategory.objects.create(
        name="Complaint", key="complaint", parent=group, default_team=team, is_complaint=True
    )
    template = RequestTemplate.objects.create(
        key="complaints", name="Complaint", category=complaint
    )
    step(template, 1, reader, target_hours=1)
    TeamMembership.objects.create(team=team, user=reader)
    with at(then):
        for number in range(RECORDS):
            assigned = new_request(
                reader, complaint, client=clinic, assignee=reader, subject=f"Follow-up {number}"
            )
            move(reader, assigned, Status.WAITING_CLIENT)
            contact(reader, assigned, ContactDirection.FROM_CLIENT)
            # A second, unassigned ticket has an independent decision the reader can review.
            decided = staff_raise(
                supervisor, template, {}, client=clinic, subject=f"Review {number}"
            )
            decide(supervisor, decided)
            decided.refresh_from_db()
            tasks.add(
                actor=supervisor,
                ticket=decided,
                expected_revision=decided.revision,
                title="Check the original complaint details",
                team=team,
                assignee=reader,
                due_date=timezone.localdate(),
            )


def fill_actions(reader, day):
    nc = nonconformance.raise_nonconformance(
        actor=reader,
        owner=reader,
        title="Missed check",
        description="One log was incomplete.",
        source="internal",
        severity="minor",
    )
    capa = capa_services.raise_capa(
        actor=reader,
        owner=reader,
        title="Repeat checks",
        problem="Incomplete logs.",
        origin="trend",
    )
    for number in range(RECORDS):
        nc.refresh_from_db()
        nonconformance.add_action(
            actor=reader,
            nc=nc,
            expected_revision=nc.revision,
            description=f"Check log {number}.",
            assignee=reader,
            due_on=day,
            reason="Assign a follow-up check for the incomplete log.",
        )
        capa.refresh_from_db()
        capa_services.add_action(
            actor=reader,
            capa=capa,
            expected_revision=capa.revision,
            kind="preventive",
            description=f"Review log {number}.",
            owner=reader,
            due_on=day,
            done_when="Supervisor initials the entry.",
            reason="Add a preventive review to catch missing log entries.",
        )


def fill_documents(reader, author, approver, team, day):
    upload = inspect_bytes("review-procedure.pdf", PDF)
    for number in range(RECORDS):
        document = new_document(author, team, number=f"SOP-REVIEW-{number:03}")
        release(author, approver, document, upload, "1", day)
        assign(author, document, person=reader)


def fill_audit(reader, supervisor, team, then):
    with at(then):
        day = timezone.localdate()
        audits.save_settings(
            actor=supervisor,
            expected_revision=0,
            action_classes="Correction",
            other_classes="Observation",
            reason="Use the laboratory's standard finding classifications.",
        )
        audit = audits.create_audit(
            actor=supervisor,
            team=team,
            manager=reader,
            lead=supervisor,
            auditors=[],
            planned_from=day,
            planned_to=day,
            **PLAN,
        )
        go(
            audits.state_independence,
            supervisor,
            audit,
            reason="Confirm the auditor does not perform the work under review.",
        )
        go(audits.start, supervisor, audit, reason="Start the audit on the planned date.")
        for number in range(RECORDS):
            record(
                audit,
                supervisor,
                statement=f"Missing bench entry {number}.",
                finding_class="Correction",
                respond_by=day + timedelta(days=1),
            )


@pytest.mark.django_db
def test_page_budget_with_two_pages_in_populated_lists(client, staff, record_property):
    reader = staff("volume-reader", "admin")
    supervisor = staff("volume-supervisor", "supervisor")
    approver = grant(staff("volume-approver", "technical"), "approve_procedures")
    team = ensure_default_team()
    for key in MODULES:
        LabModule.objects.create(key=key, is_enabled=True, revision=1)

    url = reverse("dashboard", query={"dashboard": "my-work"})
    client.force_login(reader)
    assert client.get(url).status_code == 200
    with CaptureQueriesContext(connection) as empty:
        empty_response = client.get(url)
    assert all(row.count == 0 for row in empty_response.context["queues"])

    clinics = Client.objects.bulk_create(
        [Client(name=f"Example clinic {number:03}") for number in range(RECORDS)]
    )
    then = timezone.now() - timedelta(days=14)
    fill_desk(reader, supervisor, team, clinics[0], then)
    fill_actions(reader, timezone.localdate() + timedelta(days=1))
    fill_documents(reader, supervisor, approver, team, timezone.localdate())
    fill_audit(reader, supervisor, team, then)

    with CaptureQueriesContext(connection) as full:
        response = client.get(url)
    assert response.status_code == 200
    record_property("empty_queries", len(empty))
    record_property("populated_queries", len(full))
    assert len(empty) == len(full) <= PAGE_QUERY_BOUND
    rows = response.context["queues"]
    assert len(rows) == 9
    due = next(row for row in rows if row.row.key == "due")
    # Approvals, tasks and finding responses are late. Both action types and
    # reading requests have dates but are not overdue.
    assert due.parts[0]["count"] == 3 * RECORDS
    assert client.get(due.parts[0]["url"]).context["total"] == 3 * RECORDS
    oversight = client.get(reverse("dashboard")).context["queues"]
    review = next(item for item in oversight if item.row.key == "complaints-review")
    rows = [*rows, review]
    for row in rows:
        assert row.count == (6 if row is due else 1) * RECORDS, row.label
        listed = client.get(row.url)
        assert listed.status_code == 200, row.url
        first = listed.context["page_obj"]
        assert first.paginator.count == row.count, row.label
        assert len(first) == 25 and first.has_next(), row.label
