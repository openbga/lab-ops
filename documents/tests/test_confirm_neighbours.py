"""Cases next to the confirmation round's findings. Synthetic data only."""

from unittest import mock

import pytest
from django.urls import reverse

from core.models import AuditEvent
from documents import services

from .conftest import grant, signed_submission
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
def test_a_title_only_edit_records_the_same_team_name_on_both_sides(document, lead, team):
    services.edit_document(
        actor=lead,
        document=fresh(document),
        title="Glucose assay, hexokinase",
        owner_team=team,
        expected_revision=fresh(document).revision,
        reason="Correct the details of the synthetic document.",
    )
    event = AuditEvent.objects.get(action="document.edited")
    assert event.before["owner_team_name"] == event.after["owner_team_name"] == "Chemistry"


@pytest.mark.django_db
def test_a_supervisors_stale_withdrawal_after_an_approval_is_still_offered(
    client, document, lead, director, pdf
):
    version = submitted(lead, document, pdf)
    drawn = fresh(document).revision
    services.approve_version(
        actor=director,
        document=fresh(document),
        version_id=version.pk,
        expected_revision=drawn,
        reason="Checked the draft and its file.",
    )
    client.force_login(lead)
    answer = client.post(
        reverse("documents:version-withdraw", args=[document.pk, version.pk]),
        {"expected_revision": drawn, "reason": "Wrong file."},
    )
    assert answer.status_code == 200 and answer.context["unavailable"] == ""
    assert b">Withdraw version</button>" in answer.content


@pytest.mark.django_db
def test_an_approvers_stale_return_after_an_approval_offers_nothing_but_keeps_the_reason(
    client, document, lead, director, make_user, pdf
):
    other = grant(make_user("approver5", "technical"), "approve_procedures")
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
        {**signed_submission(opened), "reason": "Section 4 is wrong."},
    )
    assert answer.status_code == 200 and answer.context["unavailable"]
    assert b">Sign return</button>" not in answer.content
    assert b"Section 4 is wrong." in answer.content


@pytest.mark.django_db
def test_an_unavailable_approval_offers_no_password_field(client, document, lead, director, pdf):
    version = submitted(lead, document, pdf)
    drawn = fresh(document).revision
    services.withdraw_version(
        actor=lead,
        document=fresh(document),
        version_id=version.pk,
        reason="Wrong file.",
        expected_revision=drawn,
    )
    client.force_login(director)
    answer = client.post(
        reverse("documents:version-approve", args=[document.pk, version.pk]),
        {"expected_revision": drawn, "confirm_password": "anything-1"},
    )
    assert answer.status_code == 200 and answer.context["unavailable"]
    assert b'name="confirm_password"' not in answer.content


@pytest.mark.django_db
def test_the_reach_check_reads_the_module_switch_once(make_user, module_on):
    from core.management.commands import seed_demo

    account = grant(make_user("approver6", "technical"), "approve_procedures")
    with mock.patch(
        "core.modules.is_enabled", wraps=__import__("core.modules").modules.is_enabled
    ) as reads:
        reach = seed_demo.held_reach(account)
    documents_reads = [call for call in reads.call_args_list if call.args == ("documents",)]
    assert len(documents_reads) == 1
    assert reach["controlled documents"] and reach["document approvals"] == {"procedure"}
