"""Accessibility of staff quality, document, training and privacy pages."""

import pytest
from accessibility import Audit, page_routes
from django.urls import reverse

from agreements.models import Agreement, Supplier
from checklists.models import ChecklistRun
from checklists.onboarding.models import OnboardingRun
from continuity.models import Disruption, Exercise
from core.concurrency import one_reading
from documents.changes.models import ChangeRecord, ChangeState
from documents.models import Version
from equipment.models import Asset
from internal_audits.models import AuditFile, ExternalAssessment, ProgrammeApproval
from inventory.models import Lot
from labeval import history
from labeval.models import SoftwareSystem, ValidationTest
from management_reviews.models import Action as ManagementAction
from nonconformance.indicator_models import Indicator, Measure
from nonconformance.models import CapaEvidenceFile, ProficiencyEvent, RecordFile, ServiceRisk, Trend
from privacy.models import Disclosure, Incident, PrivacyRequest, RequestKind
from training.competence.models import AssessmentRecord, AuthorizationRecord
from training.declarations.models import DeclarationResponse
from training.models import TrainingRecord
from training.personnel.models import Credential

pytestmark = pytest.mark.django_db(transaction=True)


def _software_pages():
    """The demo rota has a released version and test, but no completed review yet."""
    with one_reading():
        system = SoftwareSystem.objects.select_related("owner").get(
            name="Example staff rota export"
        )
        owner = system.owner
        shown = history.signing_key(owner, history.review_facts(system))
    review = history.sign_review(
        actor=owner,
        pk=system.pk,
        revision=system.revision,
        shown=shown,
        password_hash=owner.password,
        conclusion="Continue using the weekly rota export.",
    )
    version = system.approved
    test = ValidationTest.objects.get(plan__version=version)
    version_args = (system.pk, version.pk)
    plan_args = (*version_args, test.plan_id)
    return {
        "labeval:system-detail": (system.pk,),
        "labeval:history": (system.pk,),
        "labeval:review-detail": (system.pk, review.pk),
        "labeval:release-detail": version_args,
        "labeval:plan-list": version_args,
        "labeval:plan-detail": plan_args,
        "labeval:coverage": plan_args,
        "labeval:test-detail": (*plan_args, test.pk),
    }


def _record_pages():
    # Pick records with files so their detail pages offer the corresponding download histories.
    gloves = Lot.objects.get(number="GL-042")
    audit = AuditFile.objects.earliest("pk").audit_id
    action = ManagementAction.objects.get()
    record = RecordFile.objects.earliest("pk").nonconformance_id
    capa = CapaEvidenceFile.objects.select_related("action").earliest("pk").action.capa_id
    approval = ProgrammeApproval.objects.earliest("number")
    policy = Version.objects.get(document__number="POL-PRIV-001", label="2")
    disclosure = Disclosure.objects.earliest("pk")
    access = PrivacyRequest.objects.filter(kind=RequestKind.ACCESS).latest("revision")
    assessment = AssessmentRecord.objects.get(area="Dispatch desk")
    credential = Credential.objects.get()
    agreement = Agreement.objects.get(client__isnull=False)
    return {
        **_software_pages(),
        "continuity:detail": (Disruption.objects.get().pk,),
        "continuity:exercise": (Exercise.objects.get().pk,),
        "agreements:supplier": (Supplier.objects.get().pk,),
        "agreements:detail": (agreement.pk,),
        "agreements:client-list": (agreement.client_id,),
        "checklists:template": (ChecklistRun.objects.get().template_id,),
        "inventory:item": (gloves.item_id,),
        "inventory:lot": (gloves.pk,),
        "equipment:detail": (Asset.objects.get(tag="DISP-01").pk,),
        "checklists:detail": (ChecklistRun.objects.get().pk,),
        "checklists:onboarding-list": (OnboardingRun.objects.get().client_id,),
        "checklists:onboarding-detail": (OnboardingRun.objects.get().pk,),
        "management_reviews:detail": (action.review_id,),
        "management_reviews:action-detail": (action.pk,),
        "internal_audits:assessment-detail": (ExternalAssessment.objects.get().pk,),
        "internal_audits:detail": (audit,),
        "internal_audits:file-downloads": (audit,),
        "internal_audits:programme-detail": (approval.programme_id,),
        "internal_audits:programme-revision": (approval.programme_id, approval.number),
        "nonconformance:indicator-detail": (Indicator.objects.get(measure=Measure.RESPONSES).pk,),
        "nonconformance:risk-detail": (ServiceRisk.objects.get().pk,),
        "nonconformance:proficiency-detail": (ProficiencyEvent.objects.get().pk,),
        "nonconformance:detail": (record,),
        "nonconformance:file-downloads": (record,),
        "nonconformance:capa-detail": (capa,),
        "nonconformance:capa-evidence-downloads": (capa,),
        "nonconformance:trend-detail": (Trend.objects.earliest("pk").pk,),
        "documents:changes:detail": (ChangeRecord.objects.get(state=ChangeState.DRAFT).pk,),
        "documents:detail": (policy.document_id,),
        "documents:version-reading": (policy.document_id, policy.pk),
        "privacy:disclosure-accounting": (disclosure.ticket_id,),
        "privacy:disclosure-ticket": (disclosure.ticket_id,),
        "privacy:incident-detail": (Incident.objects.earliest("pk").pk,),
        "privacy:request-detail": (access.ticket_id,),
        "training:detail": (TrainingRecord.objects.earliest("pk").pk,),
        "training:declarations:detail": (DeclarationResponse.objects.get().assignment_id,),
        "training:person": (credential.person_id,),
        "training:personnel:detail": (credential.person_id, credential.pk),
        "training:competence:assessment": (assessment.pk,),
        "training:competence:authorization": (
            AuthorizationRecord.objects.get(task="Dispatch handoff").pk,
        ),
    }


def test_quality_pages(page, view, demo):
    audit = Audit(page, view)
    audit.sign_in("demo_admin", demo.password)
    audit.visit("privacy:settings")

    audit.sign_in("demo_supervisor", demo.password)
    records = _record_pages()
    for route in sorted(page_routes("quality") - records.keys() - {"privacy:settings"}):
        audit.visit(route)
    for route, args in records.items():
        audit.visit(route, reverse(route, args=args))
    audit.finish(page_routes("quality"))
