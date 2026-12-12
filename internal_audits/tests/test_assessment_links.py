"""Open corrective work atomically and keep it when correcting its external finding link."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from core import history
from core.models import AuditEvent, LabModule, RecordRevision
from core.modules import ModuleOff
from internal_audits import assessment_links as links
from internal_audits import assessment_services as assessments
from internal_audits.models import ExternalAssessment
from internal_audits.tests.conftest import fresh, today
from locations.models import PerformingLaboratory
from nonconformance.models import Capa, CapaOrigin, Nonconformance, Source

pytestmark = pytest.mark.django_db

NC = dict(title="Missing review", description="Record not countersigned.", severity="minor")
CAPA = dict(title="Review process", problem="The checklist omits the countersignature.")
REASON = "Track the change to the review process."


@pytest.fixture
def assessment(modules_on, sup):
    return assessments.create_assessment(
        actor=sup,
        kind=ExternalAssessment.Kind.INSPECTION,
        body="Example review board",
        visited_on=today(),
        laboratory=PerformingLaboratory.objects.create(code="SYN", name="Synthetic laboratory"),
    )


def add(assessment, actor, reference):
    return assessments.add_finding(
        actor=actor,
        assessment=assessment,
        expected_revision=fresh(assessment).revision,
        owner=actor,
        reference=reference,
        statement="Private statement about record review.",
        plan="Revise the checklist.",
        due_on=today(),
        reason="Transcribe the inspection findings.",
    )


@pytest.fixture
def finding(assessment, sup):
    return add(assessment, sup, "A1")


def change(service, actor, finding, **fields):
    assessment = fresh(finding.assessment)
    return service(
        actor=actor,
        assessment=assessment,
        expected_revision=assessment.revision,
        finding=finding,
        **{"reason": REASON, **fields},
    )


def test_new_records_keep_their_own_rules_and_reason(assessment, finding, aud, sup, tech, portal):
    for actor in (tech, portal):
        with pytest.raises(PermissionDenied):
            change(links.open_nonconformance, actor, finding, **NC)
    with pytest.raises(PermissionDenied):
        change(links.open_nonconformance, aud, finding, owner=tech, **NC)
    with pytest.raises(PermissionDenied):
        change(links.open_capa, aud, finding, **CAPA)
    with pytest.raises(ValidationError):
        change(links.open_capa, sup, finding, owner=portal, **CAPA)
    assert not finding.links.exists()

    nc = change(links.open_nonconformance, aud, finding, **NC)
    capa = change(links.open_capa, sup, finding, owner=tech, **CAPA)
    assert nc.source == Source.EXTERNAL_ASSESSMENT and nc.owner is None
    assert capa.origin == CapaOrigin.AUDIT and capa.owner == tech
    assert capa.laboratory == nc.laboratory == assessment.laboratory
    assert finding.links.get(nonconformance=nc).added_by == aud
    assert finding.links.get(capa=capa).added_by == sup
    for family, record in (("nc", nc), ("capa", capa)):
        assert history.read_history(tech, family, record.pk).revisions[0].reason == REASON
    seen = history.read_history(tech, "external-assessment", assessment.pk)
    assert not seen.incomplete
    assert all(row.reason == REASON for row in seen.revisions[-2:])
    assert nc.number in str(seen.current) and capa.number in str(seen.current)


def test_reciprocal_read_requires_current_staff_access(rf, finding, sup, tech, portal):
    record = change(links.open_capa, sup, finding, **CAPA)
    request = rf.get("/")
    request.user = portal
    with pytest.raises(PermissionDenied):
        links.answering_links(request, capa=record)
    request.user = tech
    assert links.answering_links(request, capa=record) == [finding.links.get()]
    type(tech).objects.filter(pk=tech.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        links.answering_links(request, capa=record)


def test_explicit_scope_and_retired_source(assessment, finding, sup):
    assert change(links.open_capa, sup, finding, laboratory=None, **CAPA).laboratory is None
    lab = assessment.laboratory
    PerformingLaboratory.objects.filter(pk=lab.pk).update(is_active=False)
    with pytest.raises(ValidationError):
        change(links.open_nonconformance, sup, finding, laboratory=lab, **NC)
    assert change(links.open_nonconformance, sup, finding, **NC).laboratory is None


@pytest.mark.parametrize(
    "service,fields,route,finish,note,status",
    [
        (links.open_capa, CAPA, "capa-detail", assessments.withdraw_finding, {}, "Withdrawn"),
        (
            links.open_nonconformance,
            NC,
            "detail",
            assessments.complete_finding,
            {"completion_note": "Checklist updated."},
            "Completed",
        ),
    ],
)
def test_reciprocal_link_until_removed(
    service, fields, route, finish, note, status, client, assessment, finding, sup, aud, tech
):
    record = change(service, sup, finding, **fields)
    link = finding.links.get()
    address = reverse(f"nonconformance:{route}", args=[record.pk])
    target = reverse("internal_audits:assessment-detail", args=[assessment.pk])
    client.force_login(tech)
    page = client.get(address)
    assert page.status_code == 200
    body = page.content.decode()
    assert f'href="{target}#finding-{finding.pk}"' in body
    assert finding.number in body and assessment.body in body and finding.statement not in body
    assert ("external-findings-heading", "External findings (1)") in page.context["toc"]
    assert not page.context["audit_findings"]
    change(finish, sup, finding, **note)
    with pytest.raises(ValidationError):
        change(service, sup, finding, **fields)
    assert f"<td>{status}</td>" in client.get(address).content.decode()

    audits = LabModule.objects.filter(key="internal_audits")
    audits.update(is_enabled=False)
    page = client.get(address)
    assert page.status_code == 200 and "external-findings-heading" not in page.content.decode()
    assert finding.number not in page.content.decode()
    audits.update(is_enabled=True)
    with pytest.raises(PermissionDenied):
        change(links.remove_link, tech, finding, link=link)
    change(links.remove_link, aud, finding, link=link, reason="Duplicate association.")
    retained = fresh(link)
    assert retained.removed_by == aud and retained.removal_reason == "Duplicate association."
    assert retained.removed_at and fresh(record).revision == record.revision
    event = AuditEvent.objects.get(action="external_assessment.finding_unlinked")
    assert event.before["number"] == record.number and event.actor == aud
    assert event.reason == retained.removal_reason
    page = client.get(address)
    assert page.status_code == 200 and "external-findings-heading" not in page.content.decode()
    with pytest.raises(ValidationError):
        change(links.remove_link, sup, finding, link=link)


def test_finding_and_link_must_belong_to_the_selected_record(assessment, finding, sup):
    other = add(assessment, sup, "A2")
    change(links.open_capa, sup, finding, **CAPA)
    with pytest.raises(ValidationError):
        change(links.remove_link, sup, other, link=finding.links.get())
    second = assessments.create_assessment(
        actor=sup, kind="inspection", body="Second board", visited_on=today()
    )
    with pytest.raises(Http404):
        links.open_capa(
            actor=sup,
            assessment=second,
            expected_revision=second.revision,
            finding=finding,
            reason=REASON,
            **CAPA,
        )
    assert finding.links.get().removed_at is None and Capa.objects.count() == 1


@pytest.mark.parametrize(
    "key,error", [("internal_audits", ModuleOff), ("nonconformance", ValidationError)]
)
def test_switches_guard_both_open_and_remove(key, error, sup, finding, rf):
    nc = change(links.open_nonconformance, sup, finding, **NC)
    link = finding.links.get()
    LabModule.objects.filter(key=key).update(is_enabled=False)
    request = rf.get("/")
    request.user = sup
    assert links.answering_links(request, nc=nc) == []
    with pytest.raises(error):
        change(links.open_capa, sup, finding, **CAPA)
    with pytest.raises(error):
        change(links.remove_link, sup, finding, link=link)
    assert not Capa.objects.exists() and fresh(link).removed_at is None


def test_assessment_history_hides_link_changes_while_nc_is_off(assessment, finding, sup, tech):
    record = change(links.open_capa, sup, finding, **CAPA)
    removal = "This association was entered in error."
    change(links.remove_link, sup, finding, link=finding.links.get(), reason=removal)
    switch = LabModule.objects.filter(key="nonconformance")
    visible = history.read_history(tech, assessments.FAMILY, assessment.pk)
    switch.update(is_enabled=False)
    hidden = history.read_history(tech, assessments.FAMILY, assessment.pk)
    assert len(hidden.entries) == len(visible.entries) - 2
    for detail in (record.number, REASON, removal):
        assert detail in str(visible) and detail not in str(hidden)
    switch.update(is_enabled=True)
    assert (
        history.read_history(tech, assessments.FAMILY, assessment.pk).boundary == visible.boundary
    )


def test_rejected_reason_or_failed_event_rolls_back_both_histories(
    assessment, finding, sup, monkeypatch
):
    revision = fresh(assessment).revision
    counts = AuditEvent.objects.count(), RecordRevision.objects.count()
    for reason in ("  ", "x" * 2001):
        with pytest.raises(ValidationError, match="reason"):
            change(links.open_nonconformance, sup, finding, reason=reason, **NC)

    original = assessments._record_change

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        assert finding.links.exists() and Nonconformance.objects.exists()
        raise RuntimeError("Synthetic event failure")

    monkeypatch.setattr(assessments, "_record_change", fail)
    with pytest.raises(RuntimeError, match="Synthetic event failure"):
        change(links.open_nonconformance, sup, finding, **NC)
    assert (AuditEvent.objects.count(), RecordRevision.objects.count()) == counts
    assert not finding.links.exists() and not Nonconformance.objects.exists()
    assert fresh(assessment).revision == revision


@pytest.mark.django_db(transaction=True)
def test_simultaneous_opens_accept_the_revision_once(assessment, finding, sup, sup2):
    revision = fresh(assessment).revision
    barrier = Barrier(2)

    def open_record(actor):
        try:
            barrier.wait(timeout=15)
            return links.open_capa(
                actor=actor,
                assessment=assessment,
                expected_revision=revision,
                finding=finding,
                reason=REASON,
                **CAPA,
            )
        except ValidationError as error:
            return error
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(open_record, [sup, sup2]))
    (error,) = [result for result in results if isinstance(result, ValidationError)]
    assert assessments.STALE in error.messages
    event = AuditEvent.objects.get(action="external_assessment.finding_opened")
    assert finding.links.get().capa == Capa.objects.get()
    assert event.after["capa_id"] == Capa.objects.get().pk
    assert fresh(assessment).revision == revision + 1


def test_database_keeps_link_identity_and_one_removal(finding, sup, aud):
    record = change(links.open_capa, sup, finding, **CAPA)
    link = finding.links.get()
    for operation in (
        lambda: finding.links.create(added_by=sup),
        lambda: finding.links.create(added_by=sup, capa=record),
        lambda: finding.links.update(removed_at=timezone.now(), removed_by=aud, removal_reason=" "),
        lambda: finding.links.update(
            added_by=aud, removed_at=timezone.now(), removed_by=sup, removal_reason="Duplicate."
        ),
        lambda: finding.links.all().delete(),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            operation()
    change(assessments.withdraw_finding, sup, finding)
    change(links.remove_link, sup, finding, link=link)
    with pytest.raises(DatabaseError), transaction.atomic():
        finding.links.update(removal_reason="Changed.")
    with pytest.raises(DatabaseError), transaction.atomic():
        finding.links.create(added_by=sup, capa=record)
    assert fresh(link).removal_reason == REASON
