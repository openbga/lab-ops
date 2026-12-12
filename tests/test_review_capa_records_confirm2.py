"""Second confirmation regressions for CAPA draft recovery and approval history."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils.html import strip_tags

from core import signoffs
from nonconformance import capa_selectors, capa_services, services
from nonconformance.models import PlanApproval
from nonconformance.tests import conftest as fixtures
from nonconformance.tests import test_capa_pages as pages
from nonconformance.tests import test_capa_services as cases
from nonconformance.tests import test_review_kept_typing_nonconformance as drafts
from nonconformance.tests.conftest import PASSWORD
from tests.test_review_capa_records_verify import waiting_form

pytestmark = pytest.mark.django_db
agent = fixtures.agent
lead = fixtures.lead
lead2 = fixtures.lead2
make_user = fixtures.make_user
module_on = fixtures.module_on
plain_static_storage = fixtures.plain_static_storage
quick_password_hasher = fixtures.quick_password_hasher
capa = pages.capa


def test_a_removal_draft_without_an_nc_revision_is_not_restored_as_current(
    client, capa, agent, lead, lead2
):
    c = SimpleNamespace(capa=capa, agent=agent, lead=lead, lead2=lead2)
    nc = cases.ready_nc(c)
    link = cases.link_nc(c, nc)
    closed = cases.close_nc(c, nc)
    url = reverse("nonconformance:capa-unlink", args=[capa.pk, link.pk])
    client.force_login(lead)
    shown = drafts.PostedControls(client.get(url)).values
    # The previous one-revision form posted the CAPA revision and reason only.
    reason = "Remove the reference to the closed incident."
    old_form = {"expected_revision": shown["expected_revision"], "reason": reason}
    services.reopen(actor=lead2, nc=closed, expected_revision=closed.revision, reason="Follow-up.")
    refused = client.post(url, old_form)
    assert refused.status_code == 200
    assert "nc_revision" in refused.context["form"].errors
    assert cases.fresh(link).removed_at is None and cases.decision(nc) == "needed"
    if refused.context["kept"] and refused.context["kept"].get("token"):
        drafts.keep_page(client, lead, refused, {})
    recovered = drafts.PostedControls(client.get(url)).values
    assert (
        recovered.get("reason", "") != reason
        or recovered.get("nc_revision") == shown["nc_revision"]
    )


def stored_revision(capa, lead, facts, meaning="approved"):
    """Represent an inconsistent stored reference on this test database only."""
    signature = signoffs.sign(
        signer=lead,
        meaning=meaning,
        record_type=capa_services.SIGNED_RECORD,
        record_id=capa.pk,
        facts=facts,
    )
    PlanApproval.objects.create(capa=capa, number=1, sign_off_id=signature.pk)
    assert signoffs.intact(signature)


@pytest.mark.parametrize("reader", ["detail", "previous-actions"])
def test_an_approval_with_no_record_object_is_reported_as_unmatched(client, capa, lead, reader):
    # The outer signature and its columns agree, but its JSON record is null.
    stored_revision(capa, lead, None)
    if reader == "previous-actions":
        assert capa_services.last_signed_actions(capa) == {}
    else:
        client.force_login(lead)
        detail = client.get(reverse("nonconformance:capa-detail", args=[capa.pk]))
        assert detail.status_code == 200 and "Does not match" in pages.main(detail)


def test_an_approval_cannot_display_signed_facts_that_identify_a_different_capa(
    client, capa, lead, agent
):
    other = capa_services.raise_capa(
        actor=lead,
        owner=agent,
        title="Evening deliveries",
        problem="The dispatch log is late.",
        origin="trend",
    )
    pages.add(other, agent)
    facts = capa_services.signed_facts(other, capa_services.plan_actions(other), 1)
    stored_revision(capa, lead, facts)
    client.force_login(lead)
    detail = pages.main(client.get(reverse("nonconformance:capa-detail", args=[capa.pk])))
    panel = detail.split('aria-labelledby="revision-1"', 1)[1].split("</section>", 1)[0]
    [approval] = capa_selectors.approvals(capa)
    assert (
        approval.intact,
        bool(capa_services.last_signed_actions(capa)),
        other.number in panel,
    ) == (False, False, False)


def test_a_reviewed_signoff_is_not_attributed_as_an_approval_in_the_panel(client, capa, lead):
    facts = capa_services.signed_facts(capa, [], 1)
    stored_revision(capa, lead, facts, meaning="reviewed")
    client.force_login(lead)
    detail = pages.main(client.get(reverse("nonconformance:capa-detail", args=[capa.pk])))
    panel = detail.split('aria-labelledby="revision-1"', 1)[1].split("</section>", 1)[0]
    assert "Does not match" in panel and "What was signed" not in panel
    text = strip_tags(panel)
    assert (
        "Approved by" in text,
        "no longer matches its checksum or the record it names" in text,
    ) == (False, False)


def test_approval_help_matches_the_response_after_loss_of_the_last_staff_role(
    client, capa, agent, lead, monkeypatch
):
    url, drawn = waiting_form(client, capa, agent, lead)
    assert list(lead.groups.values_list("name", flat=True)) == ["supervisor"]
    approve = capa_services.approve_plan

    def role_ends_before_save(**kwargs):
        lead.groups.clear()
        return approve(**kwargs)

    monkeypatch.setattr(capa_services, "approve_plan", role_ends_before_save)
    response = client.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **pages.hidden_fields(drawn),
            "confirm_username": lead.username,
            "confirm_password": PASSWORD,
        },
    )
    assert response.status_code == 403 and not PlanApproval.objects.exists()
    assert 'name="confirm_password"' not in response.content.decode()
    guide = json.loads(
        (Path(settings.BASE_DIR) / "docs/pages/nonconformance/capa-approve.json").read_text()
    )
    rules = [
        item["description"]
        for section in guide["sections"]
        for item in section.get("items", [])
        if item["label"] == "Supervisor role removed"
    ]
    unconditional = (
        "If your supervisor role is removed before you sign, signing is refused and nothing is "
        "signed. When it is removed while you sign, the page says why under Not signed "
        "(A supervisor approves a CAPA's plan.) and offers no password field and no Sign approval."
    )
    assert unconditional not in rules
