"""The class guidance on submitted finding forms and the saved laboratory rule."""

import pytest

from internal_audits import services
from internal_audits.models import Finding
from internal_audits.tests.conftest import fresh, go, tomorrow
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_review_audits_round1_forms import browser, submit
from internal_audits.tests.test_review_audits_round1_rules import finding_data, save_classes
from internal_audits.tests.test_review_audits_round3_classes import audit as audit
from internal_audits.tests.test_review_audits_round3_classes import choice
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls

pytestmark = pytest.mark.django_db


@pytest.fixture(params=["add", "edit"])
def draft(request, audit, aud, sup):
    save_classes(sup, 0, action="Follow-up", other="Observation")
    if request.param == "add":
        address = url("finding-add", audit.pk)
    else:
        finding = go(
            services.record_finding,
            aud,
            audit,
            **finding_data(finding_class="Observation"),
            reason="Document the inspection evidence.",
        )
        address = url("finding-edit", audit.pk, finding.pk)
    writer = browser(aud)
    page = writer.get(address)
    fields = PostedControls(page).values
    fields["reason"] = "Record the inspection findings."
    fields.update(
        finding_data(
            finding_class=choice(page, "Needs corrective action", "Follow-up"),
            respond_by=tomorrow().isoformat(),
            evidence="Synthetic receiving log, second shift.",
        )
    )
    return writer, address, fields


@pytest.mark.parametrize("change", ["move", "drop"])
def test_incomplete_finding_reselects_from_the_current_list_and_saves_the_preserved_draft(
    draft, audit, sup, change
):
    writer, address, fields = draft
    others = "Observation\nFollow-up" if change == "move" else "Observation"
    submit(browser(sup), url("classes"), action_classes="", other_classes=others)
    before = fresh(audit).revision
    fields["requirement"] = ""

    result = writer.post(address, fields)
    form = result.context["form"]
    assert form.has_error("requirement", "required")
    expected = (
        services.CLASS_MOVED[False]
        if change == "move"
        else "Choose a class from the laboratory's list."
    )
    assert list(form.errors["finding_class"]) == [expected]
    returned = PostedControls(result).values
    assert returned["finding_class"] == ""
    assert returned["evidence"] == fields["evidence"]
    assert returned["respond_by"] == fields["respond_by"]
    assert fresh(audit).revision == before

    current = "Follow-up" if change == "move" else "Observation"
    returned["finding_class"] = choice(result, "Needs no corrective action", current)
    returned["requirement"] = "Check the receipt against the delivery list."
    assert writer.post(address, returned).status_code == 302
    saved = Finding.objects.get(audit=audit)
    assert (saved.finding_class, saved.needs_action, saved.evidence) == (
        current,
        False,
        fields["evidence"],
    )
    assert fresh(audit).revision == before + 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("complete", [False, True], ids=["incomplete", "complete"])
def test_preexisting_audit_edit_and_class_move_are_both_explained(draft, audit, sup, complete):
    writer, address, fields = draft
    colleague = browser(sup)
    submit(colleague, url("classes"), action_classes="", other_classes="Observation\nFollow-up")
    submit(colleague, url("questions-add", audit.pk), questions="Was the shipment logged?")
    before = fresh(audit).revision
    if not complete:
        fields["requirement"] = ""

    # Both changes have committed before the auditor submits the original form.
    response = writer.post(address, fields)
    assert response.status_code == 200
    errors = response.context["form"].errors
    assert services.STALE in errors.get("__all__", [])
    assert ("requirement" in errors) == (not complete)
    returned = PostedControls(response).values
    assert (returned["finding_class"], returned["evidence"]) == ("", fields["evidence"])
    assert fresh(audit).revision == before
    assert services.CLASS_MOVED[False] in errors.get("finding_class", []), dict(errors)


@pytest.mark.parametrize("historical_rule", [False, True], ids=["no-action", "action"])
def test_retained_class_remains_selected_while_an_unrelated_field_is_corrected(
    audit, aud, sup, historical_rule
):
    name = "Intake observation"
    save_classes(
        sup, 0, action=name if historical_rule else "", other="" if historical_rule else name
    )
    due = tomorrow() if historical_rule else None
    finding = go(
        services.record_finding,
        aud,
        audit,
        **finding_data(finding_class=name, respond_by=due),
        reason="Document the inspection evidence.",
    )
    supervisor, writer = browser(sup), browser(aud)
    submit(
        supervisor,
        url("classes"),
        action_classes="" if historical_rule else name,
        other_classes=name if historical_rule else "",
    )
    address = url("finding-edit", audit.pk, finding.pk)
    fields = PostedControls(writer.get(address)).values
    fields["reason"] = "Record the inspection findings."
    submit(supervisor, url("classes"), action_classes="", other_classes="")
    fields["requirement"] = ""

    returned = writer.post(address, fields)
    assert returned.context["form"].has_error("requirement", "required")
    assert "finding_class" not in returned.context["form"].errors
    corrected = PostedControls(returned).values
    assert corrected["finding_class"] == fields["finding_class"]
    corrected["requirement"] = "Match the dated handover sheet."
    assert writer.post(address, corrected).status_code == 302
    saved = fresh(finding)
    assert (saved.finding_class, saved.needs_action, saved.respond_by) == (
        name,
        historical_rule,
        due,
    )
