"""Only synthetic staff records, no clients or network calls."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from assistants.models import Disclosure
from assistants.quality_tools import TOOLS
from assistants.schema import Context, Unavailable
from attachments.inspection import inspect_bytes
from clients.models import Client
from core.models import LabModule
from desk.services import create_request
from documents import reading, services
from documents.sample import text_pdf
from documents.tests.conftest import grant
from documents.tests.test_reviews import in_effect, new_document, review, set_period, upload
from internal_audits.models import Audit, Finding
from nonconformance.models import Capa, CapaAction, CorrectiveAction, Nonconformance, TicketLink
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db
LOOKUPS = {tool.name: tool for tool in TOOLS}
ROOT = "https://lab.example"


def account(name, role="technical", **kwargs):
    user = User.objects.create_user(name, f"{name}@example.invalid", **kwargs)
    if role:
        user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


@pytest.fixture
def staff(settings):
    settings.PUBLIC_URL = ROOT
    for key in {tool.group for tool in TOOLS}:
        LabModule.objects.create(key=key, is_enabled=True, revision=1)
    return account("reader")


@pytest.fixture
def team():
    return Team.objects.create(slug="quality", name="Quality")


def call(user, name, *, text=False, **args):
    tool = LOOKUPS[name]
    classes = frozenset([Disclosure.FACTS, Disclosure.TEXT] if text else [Disclosure.FACTS])
    if tool.many:
        args = {"limit": 25, "offset": 0, **args}
    assert tool.validator.is_valid(args)
    result = tool.handler(Context(user=user, classes=classes), args)
    projected, sent = tool.project(result, classes)
    assert (projected["items"] if tool.many else projected) == result.data
    assert set(sent) <= classes
    return result


def test_each_tool_requires_a_staff_role_and_its_own_module(staff):
    portal = account("portal", client=Client.objects.create(name="Example", account_number="X"))
    unassigned = account("unassigned", role=None)
    for name, tool in LOOKUPS.items():
        assert tool.audience == "staff"
        args = {k: 1 if k == "id" else "EXAMPLE" for k in tool.required}
        for denied in (portal, unassigned):
            with pytest.raises(Unavailable):
                call(denied, name, **args)
        switch = LabModule.objects.filter(key=tool.group)
        switch.update(is_enabled=False)
        with pytest.raises(Unavailable):
            call(staff, name, **args)
        switch.update(is_enabled=True)


def test_nonconformances_and_actions_exclude_ticket_references_and_personal_details(staff, team):
    lead = account("lead", "supervisor")
    category = RequestCategory.objects.create(
        key="restricted",
        name="Restricted",
        default_team=team,
        is_restricted=True,
        parent=RequestCategory.objects.create(key="service", name="Service"),
    )
    ticket = create_request(
        actor=lead,
        category=category,
        subject="Private matter",
        first_entry_kind="note",
        first_entry_body="Private note",
        channel="internal",
    )
    nc = Nonconformance.objects.create(
        number="NC-000111",
        title="Missing sign",
        description="Replace the sign",
        severity="minor",
        source="internal",
        raised_by=lead,
    )
    TicketLink.objects.create(nonconformance=nc, request=ticket, added_by=lead)
    action = CorrectiveAction.objects.create(
        nonconformance=nc,
        assignee=staff,
        created_by=lead,
        description="Order a sign",
        due_on=services.laboratory_today() - timedelta(days=1),
    )
    rows = call(staff, "search_nonconformances", severity="minor", mine=True).data
    assert [r["number"] for r in rows] == [nc.number]
    assert "title" not in rows[0]
    assert not call(staff, "search_nonconformances", severity="major").data
    result = call(lead, "get_nonconformance", number=nc.number, text=True)
    assert result.record == nc and result.data["description"] == nc.description
    assert {ticket.subject, ticket.number, lead.username}.isdisjoint(result.data.values())
    assert "source_request_id" not in result.data
    facts = call(staff, "get_nonconformance", number=nc.number)
    assert {"title", "description", "raised_by_id", "source_request_id"} <= (
        facts.record.get_deferred_fields()
    )
    url = ROOT + reverse("nonconformance:detail", args=[nc.pk])
    assert result.data["url"] == url
    assert call(staff, "search_nonconformance_actions", mine=True, overdue=True).data == [
        {
            "url": url,
            "number": nc.number,
            "id": action.pk,
            "status": "open",
            "due_on": action.due_on.isoformat(),
        }
    ]
    assert not call(lead, "search_nonconformance_actions", mine=True).data
    opened = call(staff, "get_nonconformance_action", id=action.pk, text=True)
    assert opened.record == action and opened.data["description"] == action.description
    CorrectiveAction.objects.filter(pk=action.pk).update(
        status="done", finished_at=timezone.now(), finished_by=staff, finish_note="Posted"
    )
    assert not call(staff, "search_nonconformance_actions", mine=True).data
    assert not call(staff, "search_nonconformances", mine=True).data
    staff.groups.clear()
    with pytest.raises(Unavailable):
        call(staff, "get_nonconformance", number=nc.number)


def test_capas_and_actions_use_stable_pages_and_filter_on_parent(staff):
    capa = Capa.objects.create(
        number="CAPA-000013",
        title="Filing",
        problem="Missing folders",
        origin="preventive",
        raised_by=staff,
    )
    actions = [
        CapaAction.objects.create(
            capa=capa,
            kind="preventive",
            owner=staff,
            created_by=staff,
            description=f"Check {index}",
            due_on=services.laboratory_today(),
            done_when="Filed",
        )
        for index in range(3)
    ]
    assert (
        call(staff, "search_capas", origin="preventive", mine=True).data[0]["number"] == capa.number
    )
    assert call(staff, "get_capa", number=capa.number, text=True).data["problem"] == capa.problem
    with pytest.raises(Unavailable):
        call(staff, "get_capa", number="CAPA-000022")
    first = call(staff, "search_capa_actions", number=capa.number, state="planned", limit=2)
    assert [r["id"] for r in first.data] == [a.pk for a in actions[:2]]
    assert first.next_offset == 2 and "description" not in first.data[0]
    last = call(staff, "search_capa_actions", number=capa.number, offset=first.next_offset)
    assert last.next_offset is None and last.data[0]["id"] == actions[-1].pk
    assert not call(staff, "search_capa_actions", number="CAPA-000022").data
    opened = call(staff, "get_capa_action", id=actions[-1].pk, text=True)
    assert opened.record == actions[-1] and opened.data["done_when"] == "Filed"
    assert opened.data["url"] == ROOT + reverse("nonconformance:capa-detail", args=[capa.pk])
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    with pytest.raises(Unavailable):
        call(staff, "get_capa_action", id=actions[-1].pk)


def test_documents_require_an_effective_version_and_to_read_checks_live_assignments(staff, team):
    lead = account("supervisor", "supervisor")
    approver = grant(account("approver"), "approve_procedures")
    document = new_document(lead, team, "DOC-01")
    other = new_document(lead, team, "DOC-02")
    today = services.laboratory_today()
    pdf = inspect_bytes("synthetic.pdf", text_pdf(["Synthetic index"]))
    current = in_effect(lead, approver, document, pdf, label="2")
    set_period(lead, document, 6)
    review(approver, document, current)
    upload(lead, document, pdf, label="next draft")
    upload(lead, other, pdf, label="draft only")
    rows = call(lead, "search_documents", team=team.name, doc_type="procedure").data
    assert [r["number"] for r in rows] == [document.number]
    assert rows[0]["current_label"] == "2" and rows[0]["last_review_on"] == today.isoformat()
    assert rows[0]["next_review"] == services.add_months(today, 6).isoformat()
    assert "title" not in rows[0]
    assert not call(staff, "search_documents", review_due=True).data
    result = call(lead, "get_document", number=document.number, text=True)
    assert result.record == document and result.data == {**rows[0], "title": document.title}
    assert result.data["url"] == ROOT + reverse("documents:detail", args=[document.pk])
    assert not {"original_name", "sha256", "change_summary", "has_review"} & result.data.keys()
    with pytest.raises(Unavailable):
        call(lead, "get_document", number=other.number, text=True)
    document.refresh_from_db()
    assignment, _ = reading.assign(
        actor=lead,
        document=document,
        expected_revision=document.revision,
        person=staff,
        reason="The reader uses this procedure in their work.",
    )
    assert call(staff, "list_to_read").data == [{**rows[0], "asked_on": today.isoformat()}]
    assert not call(lead, "list_to_read").data
    document.refresh_from_db()
    reading.remove_assignment(
        actor=lead,
        document=document,
        expected_revision=document.revision,
        assignment_id=assignment.pk,
        reason="Reassigned",
    )
    assert not call(staff, "list_to_read").data


def test_audit_findings_are_bounded_and_individually_classified(staff, team):
    today = services.laboratory_today()
    audit = Audit.objects.create(
        number="AUD-000021",
        title="Office audit",
        areas="Office",
        criteria="Lab policy",
        team=team,
        manager=staff,
        created_by=staff,
        planned_from=today,
        planned_to=today,
        started_by=staff,
        started_at=timezone.now(),
        status="in_progress",
    )
    Finding.objects.bulk_create(
        [
            Finding(
                audit=audit,
                number=n,
                statement=f"Observation {n}",
                finding_class="Observation",
                needs_action=False,
                requirement="Record retention",
                evidence="Index",
                recorded_by=staff,
            )
            for n in range(51, 0, -1)
        ]
    )
    rows = call(staff, "search_internal_audits", mine=True, team=team.name).data
    assert [r["number"] for r in rows] == [audit.number]
    facts = call(staff, "get_internal_audit", number=audit.number)
    assert facts.record == audit and len(facts.data["findings"]) == 50
    assert facts.data["findings_next_offset"] == 50
    first = facts.data["findings"][0]
    assert first["number"] == "AUD-000021-F1"
    assert first["url"] == ROOT + reverse("internal_audits:detail", args=[audit.pk])
    assert not {"statement", "requirement", "evidence"} & first.keys()
    last = call(staff, "get_internal_audit", number=audit.number, findings_offset=50, text=True)
    assert last.data["findings_next_offset"] is None
    assert [f["statement"] for f in last.data["findings"]] == ["Observation 51"]
    assert last.data["criteria"] == audit.criteria
