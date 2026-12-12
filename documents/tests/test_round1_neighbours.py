"""Cases next to the first review round's findings (.local review round 1): the other forms and
panels that the same fixes touch. Synthetic data only."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core import signing as signing_service
from documents import services
from documents.models import Version
from documents.tests.conftest import signed_submission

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


def approved(lead, director, document, pdf, label="1"):
    version = submitted(lead, document, pdf, label)
    document = fresh(document)
    services.approve_version(
        actor=director,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="Checked the draft and its file.",
    )
    return fresh(version)


@pytest.fixture
def checks(monkeypatch):
    """Every call of the signing password check, counted."""

    calls = []
    real = signing_service.check_factors

    def counted(request, **details):
        calls.append(details["password"])
        return real(request, **details)

    monkeypatch.setattr(signing_service, "check_factors", counted)
    return calls


@pytest.mark.django_db
def test_a_stale_return_by_an_approver_spends_no_password_and_keeps_the_reason(
    client, document, lead, director, team, pdf, checks
):
    version = submitted(lead, document, pdf)
    client.force_login(director)
    url = reverse("documents:version-return", args=[document.pk, version.pk])
    opened = client.get(url)
    drawn = fresh(document).revision
    services.edit_document(
        actor=lead,
        document=fresh(document),
        title="Renamed",
        owner_team=team,
        expected_revision=drawn,
        reason="Correct the details of the synthetic document.",
    )
    answer = client.post(
        url,
        {**signed_submission(opened), "reason": "Needs the new reagent."},
    )
    assert answer.status_code == 200 and b"Needs the new reagent." in answer.content
    assert b"changed after you opened" in answer.content and checks == []
    assert fresh(version).state == "in_review"


@pytest.mark.django_db
@pytest.mark.parametrize("posted", ["", "not-a-number"])
def test_a_signing_without_a_usable_revision_is_refused_without_a_sign_off(
    client, document, lead, director, pdf, posted
):
    version = submitted(lead, document, pdf)
    client.force_login(director)
    answer = client.post(
        reverse("documents:version-approve", args=[document.pk, version.pk]),
        {"expected_revision": posted, "confirm_password": PASSWORD},
    )
    assert answer.status_code == 200
    assert fresh(version).state == "in_review"


@pytest.mark.django_db
def test_a_current_signing_still_checks_the_password_once(
    client, document, lead, director, pdf, checks
):
    version = submitted(lead, document, pdf)
    client.force_login(director)
    answer = client.post(
        reverse("documents:version-approve", args=[document.pk, version.pk]),
        signed_submission(
            client.get(reverse("documents:version-approve", args=[document.pk, version.pk])),
            reason="Reviewed the document and its current version.",
        ),
    )
    assert answer.status_code == 302 and len(checks) == 1
    assert fresh(version).state == "approved"


@pytest.mark.django_db
def test_a_stale_upload_form_shows_the_version_in_effect_as_it_now_stands(
    client, document, lead, director, pdf
):
    first = approved(lead, director, document, pdf)
    drawn = fresh(document).revision
    services.schedule_version(
        actor=lead,
        document=fresh(document),
        version_id=first.pk,
        effective_from=timezone.localdate(),
        expected_revision=drawn,
        reason="Release the approved document for use.",
    )
    client.force_login(lead)
    answer = client.post(
        reverse("documents:version-add", args=[document.pk]),
        {"label": "2", "change_summary": "Second.", "expected_revision": drawn},
    )
    assert answer.status_code == 200
    assert answer.context["current"].pk == first.pk
    assert f'value="{fresh(document).revision}"'.encode() in answer.content


@pytest.mark.django_db
def test_the_version_on_its_way_shows_the_title_it_was_signed_under(
    client, document, lead, director, team, pdf
):
    version = approved(lead, director, document, pdf)
    services.edit_document(
        actor=lead,
        document=fresh(document),
        title="Glucose assay, hexokinase",
        owner_team=team,
        expected_revision=fresh(document).revision,
        reason="Correct the details of the synthetic document.",
    )
    client.force_login(lead)
    page = client.get(reverse("documents:detail", args=[document.pk]))
    assert page.context["on_way"].pk == version.pk
    assert page.context["on_way_sign_off"].signed_document == "SOP-CHEM-012 Glucose assay"
    assert b"Signed as" in page.content


@pytest.mark.django_db
def test_an_unchanged_title_shows_no_signed_as(client, document, lead, director, pdf):
    approved(lead, director, document, pdf)
    client.force_login(lead)
    page = client.get(reverse("documents:detail", args=[document.pk]))
    assert page.context["on_way_sign_off"].signed_document == ""


@pytest.mark.django_db
def test_history_lists_only_what_an_edit_changed(client, document, lead, team, make_user):
    services.edit_document(
        actor=lead,
        document=fresh(document),
        title="Glucose assay, hexokinase",
        owner_team=team,
        expected_revision=fresh(document).revision,
        reason="Correct the details of the synthetic document.",
    )
    client.force_login(lead)
    page = client.get(reverse("documents:detail", args=[document.pk]))
    (edited,) = [item for item in page.context["history"] if item["title"] == "Details edited"]
    assert edited["changes"] == [("Title", "Glucose assay", "Glucose assay, hexokinase")]


@pytest.mark.django_db
def test_in_review_with_nothing_in_review_says_none_match(client, document, lead):
    client.force_login(lead)
    page = client.get(reverse("documents:list"), {"show": "review"})
    assert b'<p class="vr-empty-title">No documents match</p>' in page.content


@pytest.mark.django_db
def test_the_oldest_first_sort_puts_documents_without_a_version_first(
    client, document, lead, director, team, pdf
):
    first = approved(lead, director, document, pdf)
    services.schedule_version(
        actor=lead,
        document=fresh(document),
        version_id=first.pk,
        effective_from=timezone.localdate(),
        expected_revision=fresh(document).revision,
        reason="Release the approved document for use.",
    )
    services.create_document(
        actor=lead, number="FRM-001", title="Log", doc_type="form", owner_team=team
    )
    client.force_login(lead)
    page = client.get(reverse("documents:list"), {"sort": "effective"})
    numbers = [row.number for row in page.context["page_obj"]]
    assert numbers == ["FRM-001", "SOP-CHEM-012"]


@pytest.mark.django_db
def test_a_scheduled_version_names_its_day_when_an_upload_is_refused(
    client, document, lead, director, pdf
):
    later = timezone.localdate() + timedelta(days=5)
    version = approved(lead, director, document, pdf)
    services.schedule_version(
        actor=lead,
        document=fresh(document),
        version_id=version.pk,
        effective_from=later,
        expected_revision=fresh(document).revision,
        reason="Release the approved document for use.",
    )
    with pytest.raises(Exception, match=later.isoformat()):
        upload(lead, document, pdf, label="2")
    assert Version.objects.filter(document=document).count() == 1


@pytest.mark.django_db
def test_an_approver_of_another_type_gets_no_document_approvals_in_the_reach_check(
    make_user, module_on
):
    from core.management.commands import seed_demo

    other = grant(make_user("approver9", "technical"), "approve_forms")
    assert seed_demo.held_reach(other)["document approvals"] == {"form"}
    roleless = grant(make_user("loose9"), "approve_forms")
    assert seed_demo.held_reach(roleless)["document approvals"] == frozenset()
