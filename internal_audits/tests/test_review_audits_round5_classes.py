"""Confirm class and revision notices on finding drafts opened before other committed edits."""

import pytest

from internal_audits import services
from internal_audits.forms import RECORDED_ACTION, recorded_label
from internal_audits.models import Finding
from internal_audits.tests.conftest import fresh, go, tomorrow
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_review_audits_round1_forms import browser, submit
from internal_audits.tests.test_review_audits_round1_forms import ongoing as ongoing
from internal_audits.tests.test_review_audits_round1_rules import finding_data
from internal_audits.tests.test_review_audits_round2_forms import history
from internal_audits.tests.test_review_audits_round3_classes import choice
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("route", ["add", "edit"])
@pytest.mark.parametrize("change", ["move", "drop"])
def test_refusal_keeps_the_draft_and_history_through_reselection(ongoing, aud, sup, route, change):
    writer, supervisor = browser(aud), browser(sup)
    (question,) = go(
        services.add_questions,
        sup,
        ongoing,
        questions="Was the delivery checked?",
        reason="Cover the planned checks.",
    )
    if route == "edit":
        finding = go(
            services.record_finding,
            aud,
            ongoing,
            **finding_data(finding_class="Major", respond_by=tomorrow()),
            reason="Document the inspection evidence.",
        )
        address = url("finding-edit", ongoing.pk, finding.pk)
    else:
        address = url("finding-add", ongoing.pk)
    page = writer.get(address)
    original = PostedControls(page).values
    original["reason"] = "Record the inspection findings."
    typed = {
        "statement": "The delivery log has a gap.",
        "evidence": "Synthetic dispatch 43.\nThe afternoon receipt is unsigned.",
        "requirement": "Receiving procedure, clause 3.",
        "respond_by": tomorrow().isoformat(),
        "question": str(question.pk),
    }
    original.update(typed, finding_class=choice(page, "Needs no corrective action", "Observation"))
    action_classes = "Major\nObservation" if change == "move" else "Major"
    submit(supervisor, url("classes"), action_classes=action_classes, other_classes="")
    submit(supervisor, url("questions-add", ongoing.pk), questions="Was the delivery dated?")
    revision, events = fresh(ongoing).revision, history(ongoing)
    findings = Finding.objects.filter(audit=ongoing).values()
    stored = list(findings.all())

    response = writer.post(address, original)
    form = response.context["form"]
    expected = (
        services.CLASS_MOVED[True]
        if change == "move"
        else "Choose a class from the laboratory's list."
    )
    assert list(form.errors["finding_class"]) == [expected]
    assert list(form.non_field_errors()) == [services.STALE]
    retry = PostedControls(response).values
    assert retry["finding_class"] == ""
    assert typed.items() <= retry.items()
    assert retry["expected_revision"] == original["expected_revision"]
    assert list(findings.all()) == stored
    assert fresh(ongoing).revision == revision and history(ongoing) == events

    retry["finding_class"] = choice(response, "Needs corrective action", "Major")
    still_stale = writer.post(address, retry)
    assert dict(still_stale.context["form"].errors) == {"__all__": [services.STALE]}
    assert typed.items() <= PostedControls(still_stale).values.items()
    assert list(findings.all()) == stored
    assert fresh(ongoing).revision == revision and history(ongoing) == events


# Adopted as a documented limit (docs/architecture.md, Internal audits): a form refused as stale
# works out the moved-class message from the finding as it stands when posted.
STALE_FORM_SAME_CLASS = pytest.mark.xfail(
    strict=True,
    reason="Documented limit: a stale finding form whose finding was meanwhile given the same "
    "class says it is stale but not that the class moved",
)


@pytest.mark.parametrize(
    "colleague_selects_same_class",
    [False, pytest.param(True, marks=STALE_FORM_SAME_CLASS)],
    ids=["evidence-edit", "same-new-class"],
)
def test_edit_explains_move_of_class_chosen_from_the_live_list(
    ongoing, aud, sup, colleague_selects_same_class
):
    finding = go(
        services.record_finding,
        aud,
        ongoing,
        **finding_data(finding_class="Observation"),
        reason="Document the inspection evidence.",
    )
    writer, colleague = browser(aud), browser(sup)
    address = url("finding-edit", ongoing.pk, finding.pk)
    opened = writer.get(address)
    draft = PostedControls(opened).values
    draft["reason"] = "Record the inspection findings."
    selected = choice(opened, "Needs corrective action", "Major")
    assert selected != draft["finding_class"]
    draft.update(
        finding_class=selected,
        evidence="Synthetic evening receipt.",
        respond_by=tomorrow().isoformat(),
    )

    # Both staff opened the finding while it was still an Observation.
    other_page = colleague.get(address)
    other = PostedControls(other_page).values
    other["reason"] = "Record the inspection findings."
    if colleague_selects_same_class:
        other.update(
            finding_class=choice(other_page, "Needs corrective action", "Major"),
            respond_by=tomorrow().isoformat(),
        )
    other["evidence"] = "Synthetic morning receipt."
    assert colleague.post(address, other).status_code == 302
    submit(colleague, url("classes"), action_classes="", other_classes="Observation\nMajor")
    revision, events = fresh(ongoing).revision, history(ongoing)
    response = writer.post(address, draft)
    form = response.context["form"]
    assert list(form.non_field_errors()) == [services.STALE]
    returned = PostedControls(response).values
    assert returned["evidence"] == draft["evidence"]
    if colleague_selects_same_class:
        assert returned["finding_class"] == choice(
            response, RECORDED_ACTION, recorded_label("Major", True)
        )
    assert fresh(finding).evidence == other["evidence"]
    assert fresh(ongoing).revision == revision and history(ongoing) == events
    assert services.CLASS_MOVED[False] in form.errors.get("finding_class", []), dict(form.errors)
