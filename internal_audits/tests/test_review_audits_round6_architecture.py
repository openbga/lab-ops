"""Check the architecture's moved-class refusal against choices from actual edit forms."""

import pytest

from internal_audits import services
from internal_audits.tests.conftest import fresh, go, tomorrow
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_review_audits_round1_forms import browser, submit
from internal_audits.tests.test_review_audits_round1_forms import ongoing as ongoing
from internal_audits.tests.test_review_audits_round1_rules import finding_data
from internal_audits.tests.test_review_audits_round3_classes import choice
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "original_class", ["Observation", "Major"], ids=["new-choice", "retained-choice"]
)
def test_architecture_claim_on_a_class_moved_after_the_form_opened(
    ongoing, aud, sup, original_class
):
    finding = go(
        services.record_finding,
        aud,
        ongoing,
        **finding_data(finding_class=original_class, respond_by=tomorrow()),
        reason="Document the inspection evidence.",
    )
    writer, supervisor = browser(aud), browser(sup)
    address = url("finding-edit", ongoing.pk, finding.pk)
    opened = writer.get(address)
    fields = PostedControls(opened).values
    fields["reason"] = "Record the inspection findings."
    selected = choice(opened, "Needs corrective action", "Major")
    assert services.parse_choice(selected) == ("Major", True)
    fields.update(finding_class=selected, evidence="Synthetic receipt 17 was checked again.")

    submit(supervisor, url("classes"), action_classes="", other_classes="Major\nObservation")
    assert fresh(ongoing).revision == int(fields["expected_revision"])
    response = writer.post(address, fields)
    saved = fresh(finding)
    if original_class == "Major":
        # Adopted with the qualified sentence (docs/architecture.md): keeping the finding's own
        # class keeps the rule it was recorded with, and the other changes are saved.
        assert response.status_code == 302
        assert (saved.finding_class, saved.needs_action) == ("Major", True)
        assert saved.evidence == "Synthetic receipt 17 was checked again."
        return
    assert response.status_code == 200, (
        f"HTTP {response.status_code}; stored class={saved.finding_class!r}, "
        f"needs_action={saved.needs_action}, evidence={saved.evidence!r}"
    )
    assert list(response.context["form"].errors["finding_class"]) == [services.CLASS_MOVED[False]]
    assert saved.evidence == finding.evidence
