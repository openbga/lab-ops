"""Audit review follows the current personnel assignment for declarations."""

import pytest
from django.urls import reverse

from audit_review.models import Source, WorkspaceUse
from audit_review.sources import ReviewScope, records_for
from audit_review.tests.conftest import review_permission
from audit_review.tests.test_workspace import url
from core.models import AuditEvent
from documents.services import laboratory_today
from training.declarations import services, signing
from training.personnel.services import set_supervisor


@pytest.mark.django_db
def test_declaration_audit_filters_and_history_exports_follow_current_scope(
    client, admin, lead, tech, make_user, module_on
):
    other = make_user("alternate", "supervisor")
    for reader in (lead, other, admin, tech):
        reader.user_permissions.add(review_permission())
    personnel = set_supervisor(
        actor=admin, person=tech, expected_revision=0, supervisor=lead, reason="New assignment."
    )
    (assignment,) = services.assign(
        actor=lead,
        people=[tech],
        title="Private declaration title",
        statement="Synthetic wording for the staff member.",
        repeat_months=6,
        first_due_on=laboratory_today(),
    )
    signed = signing.sign(
        actor=tech,
        assignment=assignment,
        expected_revision=assignment.revision,
        shown_digest=signing.preview(assignment, tech)["digest"],
        proof=None,
        has_interest=True,
        disclosure="Private details of an outside commitment.",
    )
    assignment.refresh_from_db()
    review = services.review(
        actor=lead,
        assignment=assignment,
        expected_revision=assignment.revision,
        response=signed,
        note="Private review and follow-up.",
    )
    client.force_login(tech)
    receipt = reverse("record_history:csv", args=["staff_declaration", assignment.pk])
    assert client.post(receipt).status_code == 200
    record_type = assignment._meta.label_lower
    changes = AuditEvent.objects.filter(object_type=record_type, object_id=str(assignment.pk))
    assert set(changes.values_list("action", flat=True)) == {
        "training.declaration_assigned",
        "training.declaration_signed",
        "training.declaration_reviewed",
        "record_history.exported",
    }

    def visible(actor):
        return records_for(Source.CHANGES, ReviewScope(actor) if actor else None).filter(
            pk__in=changes
        )

    assert visible(admin).count() == visible(lead).count() == visible(tech).count() == 4
    assert not visible(other).exists() and not visible(None).exists()
    client.force_login(lead)
    page = client.get(url("changes", action="training.declaration_signed"))
    assert page.context["total"] == 1
    csv = page.context["export_url"]
    audit = client.get(csv).content
    for text in (assignment.title, assignment.statement, signed.disclosure, review.note):
        assert text.encode() not in audit
    uses = WorkspaceUse.objects.filter(filters__action="training.declaration_signed")
    assert uses.exists()
    assert ReviewScope(admin).uses().filter(pk__in=uses).exists()
    assert not ReviewScope(other).uses().filter(pk__in=uses).exists()
    held = visible(lead)
    set_supervisor(
        actor=admin,
        person=tech,
        expected_revision=personnel.revision,
        supervisor=other,
        reason="New area supervisor.",
    )
    assert not held.exists()
    assert visible(other).count() == 4
    assert client.get(url("changes", action="training.declaration_signed")).context["total"] == 0
    assert b"training.declaration_signed" not in client.get(csv).content
    assert client.post(receipt).status_code in (403, 404)

    held = visible(admin)
    module_on.is_enabled = False
    module_on.save()
    assert not held.exists()
    assert not ReviewScope(admin).uses().filter(pk__in=uses).exists()
