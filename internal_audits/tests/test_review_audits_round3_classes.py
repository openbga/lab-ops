"""Finding classes across settings, draft and finding edits on separate authorized clients."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.db import transaction

from core.models import AuditEvent
from internal_audits import services
from internal_audits.forms import RECORDED_ACTION, RECORDED_NO_ACTION, recorded_label
from internal_audits.models import Finding
from internal_audits.tests.conftest import fresh, go, tomorrow
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_review_audits_round1_forms import browser, submit
from internal_audits.tests.test_review_audits_round1_rules import finding_data, save_classes
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit as in_thread
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def audit(make_audit, aud):
    row = make_audit(lead=aud)
    go(
        services.state_independence,
        aud,
        row,
        reason="The work selected is outside my responsibilities.",
    )
    return go(services.start, aud, row, reason="The audit team is ready to begin.")


def choice(page, group, name):
    options = dict(page.context["form"].fields["finding_class"].choices)[group]
    return next(value for value, label in options if label == name)


@pytest.mark.parametrize("edit", [False, True], ids=["add", "edit"])
@pytest.mark.parametrize("evidence_complete", [True, False], ids=["complete", "incomplete"])
def test_moved_class_and_any_missing_evidence_are_explained_on_the_returned_form(
    audit, aud, sup, edit, evidence_complete
):
    save_classes(sup, 0, other="Observation\nFollow-up")
    auditor, supervisor = browser(aud), browser(sup)
    if edit:
        finding = go(
            services.record_finding,
            aud,
            audit,
            **finding_data(finding_class="Observation"),
            reason="Document the inspection evidence.",
        )
        address = url("finding-edit", audit.pk, finding.pk)
    else:
        address = url("finding-add", audit.pk)
    page = auditor.get(address)
    posted = PostedControls(page).values
    posted["reason"] = "Record the inspection findings."
    posted.update(
        finding_data(
            finding_class=choice(page, "Needs no corrective action", "Follow-up"),
            evidence="Synthetic dispatch sheet 3." if evidence_complete else "",
        )
    )
    submit(supervisor, url("classes"), action_classes="Follow-up", other_classes="Observation")
    revision = fresh(audit).revision
    response = auditor.post(address, posted)
    assert response.status_code == 200
    form = response.context["form"]
    returned = PostedControls(response).values
    assert fresh(audit).revision == revision
    assert returned["statement"] == posted["statement"]
    assert returned["evidence"] == posted["evidence"]
    assert returned["finding_class"] == ""
    assert ("evidence" in form.errors) != evidence_complete
    assert services.CLASS_MOVED[True] in form.errors.get("finding_class", []), dict(form.errors)

    returned["finding_class"] = choice(response, "Needs corrective action", "Follow-up")
    returned["respond_by"] = tomorrow().isoformat()
    returned["evidence"] = "Synthetic dispatch sheet 3."
    assert auditor.post(address, returned).status_code == 302
    saved = Finding.objects.get(audit=audit)
    assert (saved.finding_class, saved.needs_action, saved.respond_by) == (
        "Follow-up",
        True,
        tomorrow(),
    )


@pytest.mark.parametrize("last_class", [False, True], ids=["another-class-remains", "last-class"])
def test_a_removed_class_can_be_replaced_using_the_returned_draft(audit, aud, sup, last_class):
    save_classes(sup, 0, other="Observation\nNote")
    auditor, supervisor = browser(aud), browser(sup)
    address = url("finding-add", audit.pk)
    page = auditor.get(address)
    posted = PostedControls(page).values
    posted["reason"] = "Record the inspection findings."
    posted.update(finding_data(finding_class=choice(page, "Needs no corrective action", "Note")))
    submit(
        supervisor,
        url("classes"),
        action_classes="",
        other_classes="" if last_class else "Observation",
    )
    refused = auditor.post(address, posted)
    assert refused.status_code == 200
    assert list(refused.context["form"].errors["finding_class"]) == [
        "Choose a class from the laboratory's list."
    ]
    assert not Finding.objects.filter(audit=audit).exists()
    draft = PostedControls(refused).values
    draft["reason"] = "Record the inspection findings."
    assert draft["evidence"] == posted["evidence"]
    if last_class:
        assert auditor.get(address).status_code == 302
        submit(supervisor, url("classes"), action_classes="", other_classes="Observation")
        page = auditor.get(address)
    else:
        page = refused
    draft["finding_class"] = choice(page, "Needs no corrective action", "Observation")
    assert auditor.post(address, draft).status_code == 302
    finding = Finding.objects.get(audit=audit)
    assert finding.finding_class == "Observation" and finding.evidence == posted["evidence"]


@pytest.mark.parametrize(
    "needs_action", [False, True], ids=["recorded-no-action", "recorded-action"]
)
def test_empty_lists_still_offer_and_save_the_recorded_class(audit, aud, sup, needs_action):
    name = "Receiving variance"
    save_classes(sup, 0, action=name if needs_action else "", other="" if needs_action else name)
    due = tomorrow() if needs_action else None
    finding = go(
        services.record_finding,
        aud,
        audit,
        **finding_data(finding_class=name, respond_by=due),
        reason="Document the inspection evidence.",
    )
    auditor, supervisor = browser(aud), browser(sup)
    submit(supervisor, url("classes"), action_classes="", other_classes="")
    address = url("finding-edit", audit.pk, finding.pk)
    page = auditor.get(address)
    field = page.context["form"]["finding_class"]
    assert [group for group, _ in field.field.choices] == [
        "",
        RECORDED_ACTION if needs_action else RECORDED_NO_ACTION,
    ]
    posted = PostedControls(page).values
    posted["reason"] = "Record the inspection findings."
    assert posted["finding_class"] == field.value()
    posted["evidence"] = "Two additional synthetic delivery receipts."
    assert auditor.post(address, posted).status_code == 302
    saved = fresh(finding)
    assert (saved.finding_class, saved.needs_action, saved.respond_by) == (name, needs_action, due)
    assert saved.evidence == posted["evidence"]


def test_session_draft_omits_a_moved_selection_and_keeps_the_other_fields(audit, aud, sup):
    save_classes(sup, 0, other="Follow-up")
    auditor, supervisor = browser(aud), browser(sup)
    address = url("finding-add", audit.pk)
    page = auditor.get(address)
    typed = finding_data(
        reason="Record the inspection findings.",
        finding_class=choice(page, "Needs no corrective action", "Follow-up"),
    )
    keep_page(auditor, aud, page, typed)
    submit(supervisor, url("classes"), action_classes="Follow-up", other_classes="")
    restored = auditor.get(address)
    controls = PostedControls(restored).values
    assert controls["finding_class"] == ""
    assert controls["evidence"] == typed["evidence"]
    controls["finding_class"] = choice(restored, "Needs corrective action", "Follow-up")
    controls["respond_by"] = tomorrow().isoformat()
    assert auditor.post(address, controls).status_code == 302
    finding = Finding.objects.get(audit=audit)
    assert (finding.finding_class, finding.needs_action, finding.evidence) == (
        "Follow-up",
        True,
        typed["evidence"],
    )


@pytest.mark.django_db(transaction=True)
def test_two_audits_can_read_the_same_list_before_either_classification_changes(
    make_audit, aud, aud2, sup
):
    save_classes(sup, 0, other="Observation")
    first = make_audit(lead=aud)
    second = make_audit(lead=aud2)
    for row, actor in ((first, aud), (second, aud2)):
        go(
            services.state_independence,
            actor,
            row,
            reason="The work selected is outside my responsibilities.",
        )
        go(services.start, actor, row, reason="The audit team is ready to begin.")
    data = finding_data(finding_class="Observation", class_rule=False)
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            initial = go(
                services.record_finding,
                aud,
                first,
                **data,
                reason="Document the inspection evidence.",
            )
            pid, worker = in_thread(
                pool,
                partial(
                    go,
                    services.record_finding,
                    aud2,
                    second,
                    reason="Document the inspection evidence.",
                    **data,
                ),
            )
            waited = wait_until_finished_or_blocked(pid, worker)
        other = worker.result(timeout=15)
    assert waited == "finished"
    assert fresh(initial).finding_class == fresh(other).finding_class == "Observation"
    assert AuditEvent.objects.filter(action="internal_audit.finding_recorded").count() == 2


def test_edit_service_keeps_a_literal_name_and_checks_the_separate_rule(audit, aud, sup):
    name = "1: Major deviation"
    save_classes(sup, 0, action=name, other="Observation")
    finding = go(
        services.record_finding,
        aud,
        audit,
        **finding_data(finding_class="Observation"),
        reason="Document the inspection evidence.",
    )
    update = partial(
        go, services.update_finding, aud, audit, finding=finding, reason="Apply the revised class."
    )
    args = finding_data(finding_class=name, respond_by=tomorrow())
    update(**args)
    assert (fresh(finding).finding_class, fresh(finding).needs_action) == (name, True)
    save_classes(sup, 1, other=name)
    update(**{**args, "class_rule": False, "respond_by": None})
    saved = fresh(finding)
    assert (saved.finding_class, saved.needs_action, saved.respond_by) == (name, False, None)


def test_recorded_class_rejoins_its_ordered_group_after_the_rule_is_restored(audit, aud, sup):
    name = "Receiving variance"
    save_classes(sup, 0, other=name)
    finding = go(
        services.record_finding,
        aud,
        audit,
        **finding_data(finding_class=name),
        reason="Document the inspection evidence.",
    )
    auditor, supervisor = browser(aud), browser(sup)
    submit(supervisor, url("classes"), action_classes=name, other_classes="Recommendation")
    address = url("finding-edit", audit.pk, finding.pk)
    page = auditor.get(address)
    # Adopted (round 3 fix): the recorded option's label names the rule it keeps.
    historical = choice(page, RECORDED_NO_ACTION, recorded_label(name, False))
    superseded = choice(page, "Needs corrective action", name)
    submit(supervisor, url("classes"), action_classes="", other_classes=f"Recommendation\n{name}")
    posted = PostedControls(page).values
    posted["reason"] = "Record the inspection findings."
    posted["finding_class"] = superseded
    posted["evidence"] = "Synthetic receipt for the remaining shift."
    refused = auditor.post(address, posted)
    assert refused.status_code == 200
    assert list(refused.context["form"].errors["finding_class"]) == [services.CLASS_MOVED[False]]
    options = dict(refused.context["form"].fields["finding_class"].choices)
    assert RECORDED_NO_ACTION not in options
    assert [label for value, label in options["Needs no corrective action"]] == [
        "Recommendation",
        name,
    ]
    returned = PostedControls(refused).values
    assert choice(refused, "Needs no corrective action", name) == historical
    returned["finding_class"] = historical
    assert auditor.post(address, returned).status_code == 302
    saved = fresh(finding)
    assert (saved.finding_class, saved.needs_action, saved.evidence) == (
        name,
        False,
        posted["evidence"],
    )
