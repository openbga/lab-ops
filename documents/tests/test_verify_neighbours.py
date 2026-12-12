"""Cases next to the verification round's findings: every form of a document warns when the
document changed between its sending and its redraw, a step no longer possible offers no submit,
the history keeps the team names it recorded, and a sign-off that cannot be read still draws the
page. Synthetic data only."""

from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import SignOff
from documents import services

from .test_round1_neighbours import approved, fresh, submitted, upload  # noqa: F401


@pytest.fixture
def document(module_on, lead, team):
    return services.create_document(
        actor=lead,
        number="SOP-CHEM-012",
        title="Glucose assay",
        doc_type="procedure",
        owner_team=team,
    )


@pytest.mark.django_db
def test_an_invalid_retirement_redrawn_after_a_change_warns_and_posts_the_new_revision(
    client, document, lead, team
):
    drawn = fresh(document).revision
    services.edit_document(
        actor=lead,
        document=fresh(document),
        title="Renamed",
        owner_team=team,
        expected_revision=drawn,
        reason="Correct the details of the synthetic document.",
    )
    client.force_login(lead)
    answer = client.post(
        reverse("documents:retire", args=[document.pk]),
        {"retired_on": timezone.localdate().isoformat(), "reason": "", "expected_revision": drawn},
    )
    assert answer.status_code == 200 and b"changed after you opened" in answer.content
    assert f'value="{fresh(document).revision}"'.encode() in answer.content


@pytest.mark.django_db
def test_an_invalid_form_of_the_current_revision_carries_no_warning(client, document, lead):
    client.force_login(lead)
    answer = client.post(
        reverse("documents:retire", args=[document.pk]),
        {"retired_on": "", "reason": "", "expected_revision": fresh(document).revision},
    )
    assert answer.status_code == 200
    assert services.STALE not in answer.context["form"].non_field_errors()


@pytest.mark.django_db
def test_a_send_form_after_the_version_was_sent_offers_no_submit(client, document, lead, pdf):
    version = upload(lead, document, pdf)
    drawn = fresh(document).revision
    services.submit_version(
        actor=lead,
        document=fresh(document),
        version_id=version.pk,
        expected_revision=drawn,
        reason="The draft is ready for approval.",
    )
    client.force_login(lead)
    answer = client.post(
        reverse("documents:version-submit", args=[document.pk, version.pk]),
        {"expected_revision": drawn},
    )
    assert answer.status_code == 200
    assert answer.context["unavailable"] == "Only a draft is sent for approval."
    assert b">Send for approval</button>" not in answer.content


@pytest.mark.django_db
def test_the_history_keeps_the_team_names_of_the_edit(client, document, lead, team):
    from teams.models import Team

    other = Team.objects.create(slug="sample-receipt", name="Sample receipt")
    services.edit_document(
        actor=lead,
        document=fresh(document),
        title="Glucose assay",
        owner_team=other,
        expected_revision=fresh(document).revision,
        reason="Correct the details of the synthetic document.",
    )
    Team.objects.filter(pk=team.pk).update(name="Analytical services")
    Team.objects.filter(pk=other.pk).update(name="Central operations")
    client.force_login(lead)
    page = client.get(reverse("documents:detail", args=[document.pk]))
    (edited,) = [item for item in page.context["history"] if item["title"] == "Details edited"]
    assert edited["changes"] == [("Owner team", "Chemistry", "Sample receipt")]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "content", ["not json", "[]", '{"record": []}', '{"record": {"document": 1}}']
)
def test_a_sign_off_that_cannot_be_read_still_draws_the_page_with_its_warning(
    client, document, lead, director, pdf, content
):
    from documents.views import _signed_document

    version = approved(lead, director, document, pdf)
    stored = SignOff.objects.get(pk=fresh(version).approval_id)
    stored.content = content
    assert _signed_document(stored, fresh(document)) == ""
    client.force_login(lead)
    with mock.patch("documents.views.signoffs.signed", side_effect=ValueError("unreadable")):
        page = client.get(reverse("documents:detail", args=[document.pk]))
    assert page.status_code == 200


@pytest.mark.django_db
def test_a_redrawn_approval_names_the_signer_as_the_redraw_reads_them(
    client, document, lead, director, pdf
):
    version = submitted(lead, document, pdf)
    client.force_login(director)
    from accounts.models import User

    User.objects.filter(pk=director.pk).update(first_name="Robin", last_name="Example")
    answer = client.post(
        reverse("documents:version-approve", args=[document.pk, version.pk]),
        {"expected_revision": fresh(document).revision, "confirm_password": "wrong-one"},
    )
    assert answer.status_code == 200 and b"Robin Example" in answer.content
