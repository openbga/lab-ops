"""Audit review does not widen access to personnel events or past searches."""

from datetime import date

import pytest
from django.urls import reverse

from attachments.inspection import inspect_bytes
from audit_review.models import Source, WorkspaceUse
from audit_review.sources import ReviewScope, records_for
from audit_review.tests.conftest import review_permission
from audit_review.tests.test_workspace import event, rows_of, url
from core.models import AuditEvent, LabModule
from training.personnel import evidence, services

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

DOWNLOAD = "training.credential_file_downloaded"
EXPORT = "record_history.exported"


def _issue(admin, person):
    return services.add_credential(
        actor=admin,
        person=person,
        kind="certification",
        name="Private dispatch certificate",
        issuer="Example Dispatch School",
        identifier="EX-128",
        issued_on=date(2025, 6, 12),
        files=[inspect_bytes("private-original.txt", b"Private certificate")],
    )


@pytest.fixture
def personnel(admin, lead, tech, client):
    for reader in (admin, lead, tech):
        reader.user_permissions.add(review_permission())
    assignment = services.set_supervisor(
        actor=admin, person=tech, supervisor=lead, reason="New supervisor.", expected_revision=0
    )
    certificate = _issue(admin, tech)
    evidence.download(
        actor=tech, person_id=tech.pk, credential_id=certificate.pk, file_id=certificate.evidence_id
    )
    client.force_login(tech)
    for family, pk in (("personnel_file", assignment.pk), ("personnel_credential", certificate.pk)):
        assert client.post(reverse("record_history:csv", args=[family, pk])).status_code == 200
    return assignment


def _changes(reader):
    return records_for(Source.CHANGES, ReviewScope(reader) if reader else None)


def test_review_scope_follows_the_record_subject_even_for_shared_export_actions(
    personnel, admin, tech, lead, make_user, module_on
):
    other = make_user("other", "supervisor")
    other.user_permissions.add(review_permission())
    own = set(
        AuditEvent.objects.filter(object_type__startswith="training.").values_list("pk", flat=True)
    )
    assert len(own) == 5
    public = event(admin, admin, action=EXPORT)
    another = _issue(admin, other)
    for reader in (tech, lead):
        assert set(_changes(reader).values_list("pk", flat=True)) == {*own, public.pk}
    assert _changes(admin).count() == 7
    assert _changes(other).exclude(pk=public.pk).get().object_id == str(another.pk)
    assert _changes(None).get() == public

    held = _changes(lead)
    tech.is_active = False
    tech.save(update_fields=["is_active"])
    assert _changes(lead).count() == 6
    assert _changes(tech).get() == public
    lead.groups.clear()
    assert held.get() == public
    admin_scope = _changes(admin)
    module_on.is_enabled = False
    module_on.save()
    assert admin_scope.get() == public


def test_old_exports_action_choices_and_people_counts_recheck_assignment(
    client, personnel, admin, tech, lead
):
    client.force_login(lead)
    page = client.get(url("changes"))
    assert page.context["total"] == 5
    assert DOWNLOAD in dict(page.context["filter_form"].fields["action"].choices)
    assert client.get(url("people")).context["summary"].totals["changes"] == 5
    export = page.context["export_url"]
    body = client.get(export).content
    assert b"Credential file" in body and b"Record history exported" in body
    for hidden in (
        b"EX-128",
        b"Private dispatch certificate",
        b"New supervisor.",
        b"private-original",
    ):
        assert hidden not in body
    services.set_supervisor(
        actor=admin,
        person=tech,
        supervisor=None,
        reason="Transferred.",
        expected_revision=personnel.revision,
    )
    assert b"Credential" not in client.get(export).content
    page = client.get(url("changes"))
    assert page.context["total"] == 0
    assert DOWNLOAD not in dict(page.context["filter_form"].fields["action"].choices)
    assert client.get(url("people")).context["summary"].totals["changes"] == 0
    client.force_login(tech)
    assert client.get(url("changes", action=DOWNLOAD)).context["total"] == 1
    tech.user_permissions.remove(review_permission())
    assert client.get(url("changes")).status_code == 403


def test_workspace_use_does_not_reveal_personnel_filters_or_historical_totals(
    client, personnel, admin, lead, tech, module_on
):
    client.force_login(admin)
    client.get(url("changes", person=tech.pk, action=DOWNLOAD))
    client.get(url("changes", action="training.supervisor_changed"))
    client.get(url("changes", person=tech.pk))
    client.get(url("people"))
    private = WorkspaceUse.objects.filter(filters__has_key="action").values("pk")
    assert private.count() == 2
    assert not records_for(Source.USES, None).filter(pk__in=private).exists()
    assert ReviewScope(admin).uses().filter(pk__in=private).count() == 2
    for reader in (lead, tech):
        client.force_login(reader)
        rows = rows_of(client.get(url("uses")))
        assert rows and all(row.cells[2].missing for row in rows)
        assert not ReviewScope(reader).uses().filter(pk__in=private).exists()
    module_on.is_enabled = False
    module_on.save()
    assert not ReviewScope(admin).uses().filter(pk__in=private).exists()


def test_document_switch_also_hides_position_events_and_filters(
    client, personnel, admin, tech, version
):
    services.set_position(
        actor=admin,
        person=tech,
        version=version,
        reason="New duties.",
        expected_revision=personnel.revision,
    )
    client.force_login(admin)
    action = "training.position_changed"
    assert client.get(url("changes", action=action)).context["total"] == 1
    assert ReviewScope(admin).uses().filter(filters__action=action).exists()
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    assert not _changes(admin).filter(action=action).exists()
    assert not ReviewScope(admin).uses().filter(filters__action=action).exists()
