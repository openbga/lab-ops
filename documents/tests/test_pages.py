"""The module's pages as each audience reaches them: who sees what, who is offered which control,
what each address answers to someone who may not use it, the approval with the password entered
again, and the download of a version's file."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import LabContact, LabModule, SignOff
from documents import services
from documents.models import Version
from documents.tests.conftest import signed_submission
from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory

from .conftest import PASSWORD, grant


def fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


@pytest.fixture
def document(module_on, lead, team):
    return services.create_document(
        actor=lead,
        number="SOP-CHEM-012",
        title="Glucose assay",
        doc_type="procedure",
        owner_team=team,
    )


def upload(lead, document, pdf, label="1"):
    document = fresh(document)
    return services.add_version(
        actor=lead,
        document=document,
        label=label,
        change_summary="First issue.",
        upload=pdf,
        expected_revision=document.revision,
    )


def submitted(lead, document, pdf, label="1"):
    version = upload(lead, document, pdf, label)
    document = fresh(document)
    services.submit_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="The draft is ready for approval.",
    )
    return fresh(version)


def effective(lead, director, document, pdf, label="1", day=None):
    version = submitted(lead, document, pdf, label)
    document = fresh(document)
    services.approve_version(
        actor=director,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="Checked the draft and its file.",
    )
    document = fresh(document)
    services.schedule_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        effective_from=day or timezone.localdate(),
        expected_revision=document.revision,
        reason="Release the approved document for use.",
    )
    return fresh(version)


def url_of_approval(document, version):
    return reverse("documents:version-approve", args=[document.pk, version.pk])


def signed_in(client, user):
    client.force_login(user)
    return client


@pytest.mark.django_db
def test_every_staff_role_reads_the_list_and_the_version_in_effect(
    client, document, lead, director, tech, agent, pdf
):
    current = effective(lead, director, document, pdf)
    draft = upload(lead, document, pdf, label="2")
    for account in (tech, agent):
        signed_in(client, account)
        listing = client.get(reverse("documents:list"))
        assert listing.status_code == 200 and b"SOP-CHEM-012" in listing.content
        page = client.get(reverse("documents:detail", args=[document.pk]))
        assert page.status_code == 200
        # Markup, not words: the page's help quotes every label.
        assert b'id="current-heading"' in page.content
        assert b'id="versions-heading"' not in page.content
        assert b'id="history-heading"' not in page.content
        for name in ("version-add", "edit", "retire"):
            assert reverse(f"documents:{name}", args=[document.pk]).encode() not in page.content
        answer = client.get(reverse("documents:version-file", args=[document.pk, current.pk]))
        assert answer.status_code == 200 and answer["Content-Disposition"].startswith("attachment")
        assert answer["X-Content-Type-Options"] == "nosniff"
        assert bytes(answer.content) == bytes(pdf.data)
        # A draft is not theirs to read: it does not exist for them.
        assert (
            client.get(reverse("documents:version-file", args=[document.pk, draft.pk])).status_code
            == 404
        )
        for name in ("version-submit", "version-approve", "version-withdraw", "version-schedule"):
            assert (
                client.get(reverse(f"documents:{name}", args=[document.pk, draft.pk])).status_code
                == 404
            )
        for name in ("edit", "retire", "version-add"):
            assert client.get(reverse(f"documents:{name}", args=[document.pk])).status_code == 403
        assert client.get(reverse("documents:create")).status_code == 403


@pytest.mark.django_db
def test_no_role_and_portal_accounts_reach_nothing(
    client, document, lead, director, no_role, portal, pdf
):
    current = effective(lead, director, document, pdf)
    urls = [
        reverse("documents:list"),
        reverse("documents:create"),
        reverse("documents:detail", args=[document.pk]),
        reverse("documents:version-file", args=[document.pk, current.pk]),
        reverse("documents:version-add", args=[document.pk]),
    ]
    for account in (no_role, portal):
        signed_in(client, account)
        for url in urls:
            assert client.get(url).status_code in (403, 404), (account, url)


@pytest.mark.django_db
def test_module_off_every_address_is_not_found(client, document, lead, module_on):
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    signed_in(client, lead)
    for url in (
        reverse("documents:list"),
        reverse("documents:detail", args=[document.pk]),
        reverse("documents:create"),
    ):
        assert client.get(url).status_code == 404
        assert client.post(url).status_code == 404


@pytest.mark.django_db
def test_a_supervisor_adds_a_document_and_uploads_a_version(client, module_on, lead, team, pdf):
    signed_in(client, lead)
    answer = client.post(
        reverse("documents:create"),
        {
            "number": "POL-001",
            "title": "Privacy policy",
            "doc_type": "policy",
            "owner_team": team.pk,
        },
    )
    assert answer.status_code == 302
    document = services.Document.objects.get(number="POL-001")
    upload_url = reverse("documents:version-add", args=[document.pk])
    page = client.get(upload_url)
    assert page.status_code == 200
    from django.core.files.uploadedfile import SimpleUploadedFile

    version_fields = {
        "label": "1",
        "change_summary": "First issue.",
        "expected_revision": document.revision,
    }
    refused = client.post(
        upload_url,
        {
            **version_fields,
            "upload": [
                SimpleUploadedFile(name, bytes(pdf.data), "application/pdf")
                for name in ("policy.pdf", "other-policy.pdf")
            ],
        },
    )
    assert refused.status_code == 200
    assert refused.context["form"].errors["upload"] == ["Choose one file."]
    assert not document.versions.exists()

    answer = client.post(
        upload_url,
        {
            **version_fields,
            "upload": SimpleUploadedFile("policy.pdf", bytes(pdf.data), "application/pdf"),
        },
    )
    assert answer.status_code == 302, answer.content.decode()[:2000]
    version = Version.objects.get(document=document)
    assert version.state == "draft" and version.original_name == "policy.pdf"
    page = client.get(reverse("documents:detail", args=[document.pk]))
    version = Version.objects.get(document=document)
    assert (
        reverse("documents:version-submit", args=[document.pk, version.pk]).encode() in page.content
    )
    assert b'id="versions-heading"' in page.content


@pytest.mark.django_db
def test_an_approver_signs_with_the_password_entered_again(client, document, lead, director, pdf):
    version = submitted(lead, document, pdf)
    LabContact.objects.create(
        laboratory_id=INITIAL_LABORATORY_ID,
        kind="director",
        name="Dr. Example Director",
        title="CLIA director",
    )
    remote = PerformingLaboratory.objects.create(name="Example satellite laboratory", code="SAT")
    LabContact.objects.create(laboratory=remote, kind="director", name="Dr. Satellite Director")
    signed_in(client, director)
    page = client.get(reverse("documents:detail", args=[document.pk]))
    assert url_of_approval(document, version).encode() in page.content
    url = reverse("documents:version-approve", args=[document.pk, version.pk])
    form = client.get(url)
    assert form.status_code == 200
    assert version.sha256.encode() in form.content and b"Dr. Example Director" in form.content
    assert b"Dr. Satellite Director" not in form.content
    wrong = client.post(
        url,
        signed_submission(
            client.get(url), "not-it", reason="Reviewed the document and its current version."
        ),
    )
    assert wrong.status_code == 200 and b"Incorrect password" in wrong.content
    assert not SignOff.objects.exists()
    right = client.post(
        url, signed_submission(wrong, reason="Reviewed the document and its current version.")
    )
    assert right.status_code == 302
    version = fresh(version)
    assert version.state == "approved" and version.approval.signed_by_id == director.pk


@pytest.mark.django_db
def test_a_stale_approval_form_is_drawn_again_with_the_document_as_it_stands(
    client, document, lead, director, team, pdf
):
    version = submitted(lead, document, pdf)
    drawn = fresh(document).revision
    services.edit_document(
        actor=lead,
        document=fresh(document),
        title="Glucose assay, revised title",
        owner_team=team,
        expected_revision=drawn,
        reason="Correct the details of the synthetic document.",
    )
    signed_in(client, director)
    url = reverse("documents:version-approve", args=[document.pk, version.pk])
    answer = client.post(url, {"expected_revision": drawn, "confirm_password": PASSWORD})
    assert answer.status_code == 200
    assert b"changed after you opened" in answer.content
    assert b"Glucose assay, revised title" in answer.content
    assert f'value="{fresh(document).revision}"'.encode() in answer.content
    assert not SignOff.objects.exists()


@pytest.mark.django_db
def test_an_approver_of_another_type_reads_only_the_version_in_effect(
    client, document, lead, director, policy_approver, pdf
):
    version = submitted(lead, document, pdf)
    signed_in(client, policy_approver)
    assert (
        client.get(reverse("documents:version-approve", args=[document.pk, version.pk])).status_code
        == 404
    )
    assert (
        client.get(reverse("documents:version-file", args=[document.pk, version.pk])).status_code
        == 404
    )


@pytest.mark.django_db
def test_a_scheduled_version_is_not_in_effect_before_its_day(
    client, document, lead, director, tech, pdf
):
    later = effective(lead, director, document, pdf, day=timezone.localdate() + timedelta(days=3))
    signed_in(client, tech)
    page = client.get(reverse("documents:detail", args=[document.pk]))
    assert b'id="current-heading"' in page.content
    assert (
        reverse("documents:version-file", args=[document.pk, later.pk]).encode() not in page.content
    )
    assert (
        client.get(reverse("documents:version-file", args=[document.pk, later.pk])).status_code
        == 404
    )


@pytest.mark.django_db
def test_list_filters(client, document, lead, director, tech, team, pdf):
    effective(lead, director, document, pdf)
    other = services.create_document(
        actor=lead,
        number="FRM-007",
        title="Specimen rejection log",
        doc_type="form",
        owner_team=team,
    )
    signed_in(client, tech)

    def rows(answer):
        return answer.content.decode().count('class="vr-row-link'), answer.content.decode()

    count, html = rows(client.get(reverse("documents:list"), {"doc_type": "form"}))
    assert count == 1 and ">FRM-007</a>" in html
    count, html = rows(client.get(reverse("documents:list"), {"q": "glucose"}))
    assert count == 1 and ">SOP-CHEM-012</a>" in html
    assert other.pk


@pytest.mark.django_db
def test_an_approvers_return_posted_after_the_approval_keeps_the_reason(
    client, document, lead, director, make_user, pdf
):
    """Two approvers open the version in review; one approves it; the other's return, drawn
    before, is refused as stale with its reason kept, and nothing is withdrawn."""
    other = grant(make_user("approver2", "technical"), "approve_procedures")
    version = submitted(lead, document, pdf)
    client.force_login(other)
    url = reverse("documents:version-return", args=[document.pk, version.pk])
    opened = client.get(url)
    drawn = fresh(document).revision
    services.approve_version(
        actor=director,
        document=fresh(document),
        version_id=version.pk,
        expected_revision=drawn,
        reason="Checked the draft and its file.",
    )
    answer = client.post(
        url,
        {**signed_submission(opened), "reason": "Section 4 needs the new reagent."},
    )
    assert answer.status_code == 200
    assert b"changed after you opened" in answer.content
    assert b"Section 4 needs the new reagent." in answer.content
    assert fresh(version).state == "approved"


@pytest.mark.django_db
def test_a_supervisor_role_removed_while_the_form_was_open(client, document, lead, team):
    drawn = fresh(document).revision
    signed_in(client, lead)
    lead.groups.clear()
    from django.contrib.auth.models import Group

    lead.groups.add(Group.objects.get_or_create(name="technical")[0])
    url = reverse("documents:edit", args=[document.pk])
    # Same revision: the change is simply not theirs any more.
    answer = client.post(
        url,
        {
            "reason": "Correct the details of the synthetic document.",
            "title": "Renamed",
            "owner_team": team.pk,
            "expected_revision": drawn,
        },
    )
    assert answer.status_code == 403
    assert fresh(document).title == "Glucose assay"


@pytest.mark.django_db
def test_a_service_refusal_keeps_the_typing(client, document, lead, team):
    """The role is removed after the view read the account and before the service held it: the
    service refuses, and the form is drawn again with what was typed."""
    from unittest import mock

    from django.core.exceptions import PermissionDenied

    signed_in(client, lead)
    url = reverse("documents:edit", args=[document.pk])
    with mock.patch(
        "documents.services.edit_document", side_effect=PermissionDenied(services.MANAGE_REFUSAL)
    ):
        answer = client.post(
            url,
            {
                "reason": "Correct the details of the synthetic document.",
                "title": "Glucose, typed",
                "owner_team": team.pk,
                "expected_revision": 1,
            },
        )
    assert answer.status_code == 200 and b"Glucose, typed" in answer.content


@pytest.mark.django_db
def test_a_wrong_password_on_a_stale_form_says_it_changed_and_posts_the_current_revision(
    client, document, lead, director, team, pdf
):
    version = submitted(lead, document, pdf)
    drawn = fresh(document).revision
    services.edit_document(
        actor=lead,
        document=fresh(document),
        title="Glucose, new title",
        owner_team=team,
        expected_revision=drawn,
        reason="Correct the details of the synthetic document.",
    )
    signed_in(client, director)
    url = reverse("documents:version-approve", args=[document.pk, version.pk])
    answer = client.post(url, {"expected_revision": drawn, "confirm_password": "wrong"})
    assert answer.status_code == 200
    assert b"changed after you opened" in answer.content
    assert b"Glucose, new title" in answer.content
    assert f'value="{fresh(document).revision}"'.encode() in answer.content


@pytest.mark.django_db
def test_withdrawn_and_retired_versions_are_for_supervisors_and_approvers_only(
    client, document, lead, director, tech, pdf
):
    first = effective(lead, director, document, pdf, label="1")
    second = effective(lead, director, document, pdf, label="2")
    withdrawn = upload(lead, document, pdf, label="3")
    services.withdraw_version(
        actor=lead,
        document=fresh(document),
        version_id=withdrawn.pk,
        reason="Wrong file.",
        expected_revision=fresh(document).revision,
    )
    assert fresh(first).status(timezone.localdate()) == "retired"
    for account, expected in ((tech, 404), (lead, 200), (director, 200)):
        signed_in(client, account)
        for version in (first, withdrawn):
            url = reverse("documents:version-file", args=[document.pk, version.pk])
            assert client.get(url).status_code == expected, (account, version.label)
        url = reverse("documents:version-file", args=[document.pk, second.pk])
        assert client.get(url).status_code == 200
    # A version's file is reached only under its own document.
    other = services.create_document(
        actor=lead, number="FRM-001", title="Log", doc_type="form", owner_team=document.owner_team
    )
    signed_in(client, lead)
    assert (
        client.get(reverse("documents:version-file", args=[other.pk, second.pk])).status_code == 404
    )


@pytest.mark.django_db
def test_retired_documents_leave_the_current_list(client, document, lead, director, tech, pdf):
    effective(lead, director, document, pdf)
    services.retire_document(
        actor=lead,
        document=fresh(document),
        retired_on=timezone.localdate(),
        reason="No longer performed.",
        expected_revision=fresh(document).revision,
    )
    signed_in(client, tech)
    assert b">SOP-CHEM-012</a>" not in client.get(reverse("documents:list")).content
    page = client.get(reverse("documents:list"), {"show": "retired"})
    assert b">SOP-CHEM-012</a>" in page.content
    page = client.get(reverse("documents:detail", args=[document.pk]))
    assert b"This document was retired on <time" in page.content


@pytest.mark.django_db
def test_the_director_is_on_the_profile_and_not_on_security_settings(client, admin, module_on):
    from core.models import Lab

    Lab.objects.get_or_create(pk=1, defaults={"name": "Example Laboratory"})
    LabContact.objects.create(
        laboratory_id=INITIAL_LABORATORY_ID, kind="director", name="Dr. Example Director"
    )
    signed_in(client, admin)
    profile = client.get(reverse("lab-profile", args=[INITIAL_LABORATORY_ID]))
    assert b"Laboratory director" in profile.content and b"Dr. Example Director" in profile.content
    settings_page = client.get(reverse("security-settings"))
    assert settings_page.status_code == 200 and b"Dr. Example Director" not in settings_page.content
    form = client.get(reverse("lab-contact-edit", args=[INITIAL_LABORATORY_ID, "director"]))
    assert form.status_code == 200 and b"laboratory director" in form.content.lower()


@pytest.mark.django_db
def test_the_download_is_named_after_the_number_and_label(client, document, lead, director, pdf):
    current = effective(lead, director, document, pdf, label="2.1")
    signed_in(client, lead)
    answer = client.get(reverse("documents:version-file", args=[document.pk, current.pk]))
    assert answer["Content-Disposition"] == 'attachment; filename="SOP-CHEM-012-version-2.1.pdf"'


@pytest.mark.django_db
def test_a_director_change_stays_out_of_the_security_settings_history(admin, module_on):
    from core import lab_profile
    from core.models import Lab
    from core.security_settings_views import history

    Lab.objects.get_or_create(pk=1, defaults={"name": "Example Laboratory"})
    for kind in ("director", "security"):
        lab_profile.save_contact(
            actor=admin,
            kind=kind,
            values={"name": f"Example {kind}"},
            expected_revision=0,
            reason="Synthetic.",
        )
    kinds = [event.after.get("kind") for event in history()]
    assert kinds == ["security"]


@pytest.mark.django_db
@pytest.mark.confirmation
def test_an_account_without_a_password_is_told_it_cannot_sign_an_approval(
    client, document, lead, director, pdf
):
    version = submitted(lead, document, pdf)
    director.set_unusable_password()
    director.save()
    signed_in(client, director)
    url = url_of_approval(document, version)
    answer = client.post(
        url,
        signed_submission(
            client.get(url), "anything-1", reason="Reviewed the document and its current version."
        ),
    )
    assert answer.status_code == 200
    assert b"this approval cannot be signed" in answer.content
    assert fresh(version).state == "in_review"
