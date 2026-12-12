"""The training page, dialogs and downloads share a current, person-specific scope."""

from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from pytest_django.asserts import assertContains, assertNotContains, assertRedirects

from core.models import LabModule
from documents.services import laboratory_today
from documents.tests.test_reading_roles import retire
from training import services as training
from training.personnel import services
from training.personnel.models import Credential, PersonnelFile
from training.tests.test_competence import assess, grant

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


def page(action, person, *args):
    return reverse(f"training:personnel:{action}", args=[person.pk, *args])


def history(person):
    return reverse("training:person", args=[person.pk])


def fields(**changes):
    return {
        "kind": "certification",
        "name": "Example dispatch certificate",
        "issuer": "Example training centre",
        "identifier": "DS-439",
        "issued_on": laboratory_today() - timedelta(days=10),
        "valid_until": laboratory_today(),
        **changes,
    }


@pytest.fixture
def assignment(lead, admin, tech):
    return services.set_supervisor(
        actor=admin, person=tech, supervisor=lead, expected_revision=0, reason="New coordinator."
    )


@pytest.fixture
def credential(admin, tech):
    return services.add_credential(actor=admin, person=tech, **fields())


def test_own_pages_bring_together_scoped_records(client, tech, lead, assignment, basic, credential):
    record = training.create_record(actor=lead, **basic)
    for number in range(4):
        assessment = assess(lead, tech, area=f"Review station {number}")
        authorization = grant(lead, tech, task=f"Book station {number}")
    grant(lead, lead, task="Supervisor only")
    client.force_login(tech)
    for url in (reverse("training:list"), history(tech)):
        response = client.get(url)
        assert "no-store" in response["Cache-Control"]
        for value in (
            basic["topic"],
            credential.name,
            "Due today",
            page("detail", tech, credential.pk),
            reverse("training:competence:assessment", args=[assessment.record_id]),
            reverse("training:competence:authorization", args=[authorization.record_id]),
            f"?person={tech.pk}&amp;kind=assessment",
            f"?person={tech.pk}&amp;kind=authorization",
            reverse("record_history:detail", args=["personnel_file", assignment.pk]),
        ):
            assertContains(response, value)
        for value in (
            "Review station 0",
            "Book station 0",
            "Supervisor only",
            reverse("training:detail", args=[record.record_id]),
            page("supervisor", tech),
            page("create", tech),
        ):
            assertNotContains(response, value)
    response = client.get(page("detail", tech, credential.pk))
    assertContains(response, credential.identifier)
    assertContains(
        response, reverse("record_history:detail", args=["personnel_credential", credential.pk])
    )
    for name in ("edit", "withdraw"):
        url = page(name, tech, credential.pk)
        assertNotContains(response, url)
        assert client.get(url).status_code == 403
        assert client.post(url, fields(expected_revision=1, reason="Change")).status_code == 403


def test_unassigned_supervisor_keeps_training_access_only(
    client, lead, tech, basic, make_user, assignment, credential, portal
):
    unrelated = make_user("different-manager", "supervisor")
    record = training.create_record(actor=lead, **basic)
    client.force_login(unrelated)
    response = client.get(history(tech), {"q": "orientation"})
    assertContains(response, reverse("training:detail", args=[record.record_id]))
    assertContains(response, f"{reverse('training:competence:list')}?person={tech.pk}")
    assertNotContains(response, 'id="personnel-heading"')
    assertNotContains(response, 'id="credentials-heading"')
    assertNotContains(response, credential.name)
    assertNotContains(
        response, reverse("record_history:detail", args=["personnel_file", assignment.pk])
    )
    for reader in (unrelated, portal):
        client.force_login(reader)
        for url in (
            page("supervisor", tech),
            page("position", tech),
            page("create", tech),
            page("detail", tech, credential.pk),
            page("edit", tech, credential.pk),
            page("withdraw", tech, credential.pk),
        ):
            response = client.get(url, HTTP_X_VR_FORM="1")
            assert response.status_code == 403
            assert "no-store" in response["Cache-Control"]
            assert credential.name.encode() not in response.content
        assert client.post(page("create", tech), fields()).status_code == 403
    assert Credential.objects.count() == 1


def test_only_admin_changes_supervisor_and_old_dialog_is_revoked(
    client, lead, tech, admin, make_user
):
    alternate = make_user("alternate", "supervisor")
    url = page("supervisor", tech)
    client.force_login(admin)
    response = client.get(url)
    lookup = reverse("lookup", args=["personnel-supervisors"])
    assertContains(response, f'data-vr-lookup="{lookup}?person={tech.pk}"')
    assert not PersonnelFile.objects.exists()
    data = {"supervisor": lead.pk, "expected_revision": 0}
    assertContains(client.post(url, data), "This field is required.")
    assertRedirects(client.post(url, data | {"reason": "First assignment."}), history(tech))
    client.force_login(lead)
    assert client.get(url).status_code == 403
    assertContains(client.get(page("create", tech)), "Credential details")
    client.force_login(admin)
    replacement = {"supervisor": alternate.pk, "reason": "New team.", "expected_revision": 1}
    assertRedirects(client.post(url, replacement), history(tech))
    stale = client.post(url, replacement | {"reason": "Unsent change."}, HTTP_X_VR_FORM="1")
    assertContains(stale, "This record changed after you opened it.")
    assertContains(stale, "Unsent change.")
    client.force_login(lead)
    assert client.post(page("create", tech), fields(), HTTP_X_VR_FORM="1").status_code == 403
    assert not Credential.objects.exists()
    client.force_login(alternate)
    assertContains(client.get(history(tech)), page("create", tech))


def test_position_is_an_exact_controlled_version(client, lead, tech, assignment, version, settings):
    client.force_login(lead)
    url = page("position", tech)
    lookup = reverse("lookup", args=["personnel-positions"])
    assertContains(client.get(url), f'data-vr-lookup="{lookup}?person={tech.pk}"')
    data = {"version": version.pk, "expected_revision": 1, "reason": "Current duties."}
    assertRedirects(client.post(url, data), history(tech))
    download = reverse("documents:version-file", args=[version.document_id, version.pk])
    client.force_login(tech)
    assertContains(client.get(history(tech)), download)
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    held = client.get(history(tech))
    assertContains(held, "Awaiting scan")
    assertNotContains(held, download)
    settings.ATTACHMENT_SCANNER_SOCKET = ""
    assert client.get(url).status_code == 403
    retire(lead, version.document, laboratory_today(), days=0)
    assertNotContains(client.get(history(tech)), download)
    client.force_login(lead)
    assertContains(client.get(history(tech)), "No longer in effect")
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    response = client.get(history(tech))
    assert not response.context["personnel"]["documents"]
    assert not response.context["personnel"]["position"]
    # The help drawer still explains the optional field.
    for text in (version.document.number, download, url):
        assertNotContains(response, text)
    assert client.get(url).status_code == 404
    assert client.post(url, data).status_code == 404


def test_invalid_upload_and_dates_keep_inputs_without_disclosing_filename(client, admin, tech):
    client.force_login(admin)
    url = page("create", tech)
    assert not client.get(url).context["form"].is_bound
    response = client.post(
        url,
        fields(files=SimpleUploadedFile("sensitive-title.pdf", b"Wrong contents")),
        HTTP_X_VR_FORM="1",
    )
    assertContains(response, "Choose files again")
    assertContains(response, fields()["name"])
    assertNotContains(response, "sensitive-title")
    response = client.post(url, fields(valid_until=laboratory_today() - timedelta(days=11)))
    assertContains(response, "Enter the issue date or a later date.")
    assertContains(response, fields()["issuer"])
    assert not Credential.objects.exists()


def test_credential_correction_and_withdrawal_keep_previous_downloads(
    client, admin, tech, lead, assignment, module_on
):
    client.force_login(lead)
    first = SimpleUploadedFile("private-title.txt", b"Initial copy")
    result = client.post(page("create", tech), fields(files=first))
    credential = Credential.objects.get()
    detail = page("detail", tech, credential.pk)
    first_url = page("file", tech, credential.pk, credential.evidence_id)
    assertRedirects(result, detail)
    assertNotContains(client.get(detail), "private-title")
    edit = page("edit", tech, credential.pk)
    correction = client.get(edit)
    assertContains(correction, "Remove current file")
    assertContains(correction, fields()["identifier"])
    assert not correction.context["form"].is_bound
    update = fields(identifier="DS-440", reason="Correct issuer number.", expected_revision=1)
    assertRedirects(client.post(edit, update), detail)
    assertContains(client.get(detail), first_url)
    response = client.post(edit, update | {"identifier": "STALE"}, HTTP_X_VR_FORM="1")
    assertContains(response, "This record changed after you opened it.")
    assertContains(response, "STALE")
    replacement = SimpleUploadedFile("updated.txt", b"Second copy")
    assertRedirects(
        client.post(edit, update | {"files": replacement, "expected_revision": 2}), detail
    )
    credential.refresh_from_db()
    second_url = page("file", tech, credential.pk, credential.evidence_id)
    assert first_url != second_url
    assertRedirects(
        client.post(edit, update | {"remove_file": "on", "expected_revision": 3}), detail
    )
    assertNotContains(client.get(detail), ">Download file</a>")
    withdrawal = page("withdraw", tech, credential.pk)
    assertRedirects(
        client.post(withdrawal, {"reason": "Superseded.", "expected_revision": 4}), detail
    )
    response = client.get(detail)
    assertContains(response, "Superseded.")
    assertNotContains(response, edit)
    assertNotContains(response, withdrawal)
    assertContains(response, first_url)
    assertContains(response, second_url)
    client.force_login(tech)
    for url, content in ((first_url, b"Initial copy"), (second_url, b"Second copy")):
        download = client.get(url)
        assert download.content == content
        assert download["Content-Type"] == "text/plain"
        assert "attachment;" in download["Content-Disposition"]
        assert "private-title" not in download["Content-Disposition"]
        assert "no-store" in download["Cache-Control"]
    client.force_login(admin)
    assert client.get(page("file", lead, credential.pk, credential.evidence_id)).status_code == 404
    assert client.get(page("detail", lead, credential.pk)).status_code == 404
    services.set_supervisor(
        actor=admin, person=tech, supervisor=None, expected_revision=1, reason="Moved."
    )
    client.force_login(lead)
    assert client.get(first_url).status_code == 403
    module_on.is_enabled = False
    module_on.save()
    client.force_login(admin)
    for url in (
        first_url,
        second_url,
        detail,
        edit,
        withdrawal,
        page("create", tech),
        page("supervisor", tech),
    ):
        assert client.get(url).status_code == 404


def test_former_staff_can_be_read_and_assignments_cleared_without_reassigning(
    client, admin, tech, lead, assignment, credential
):
    tech.is_active = False
    tech.save(update_fields=["is_active"])
    client.force_login(lead)
    response = client.get(history(tech))
    assertContains(response, credential.name)
    assertNotContains(response, page("create", tech))
    assertContains(client.post(page("create", tech), fields()), "no longer eligible")
    assert Credential.objects.count() == 1
    url = page("withdraw", tech, credential.pk)
    assertRedirects(
        client.post(url, {"expected_revision": 1, "reason": "Ended."}),
        page("detail", tech, credential.pk),
    )
    client.force_login(admin)
    url = page("supervisor", tech)
    # A pending change from before deactivation must not turn into a removal.
    data = {"expected_revision": assignment.revision, "reason": "New team."}
    assertContains(client.post(url, data | {"supervisor": admin.pk}), "no longer eligible")
    assignment.refresh_from_db()
    assert assignment.supervisor == lead
    assertRedirects(client.post(url, data), history(tech))
    assignment.refresh_from_db()
    assert assignment.supervisor is None
    client.force_login(lead)
    assert client.get(history(tech)).status_code == 404
