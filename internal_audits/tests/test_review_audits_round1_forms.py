"""Round 1. Submit the forms two staff actually opened on the same synthetic audit."""

import pytest
from django.test import Client
from django.urls import reverse

from core import modules
from core.models import SignOff
from internal_audits import services
from internal_audits.models import Answer, AuditStatus, Finding
from internal_audits.tests.conftest import PASSWORD, fresh, go, prepare_and_sign, tomorrow
from internal_audits.tests.test_pages import form_inputs, main, record, url
from teams.models import Team

pytestmark = pytest.mark.django_db


def browser(person):
    client = Client()
    client.force_login(person)
    return client


def open_form(client, address):
    page = client.get(address)
    assert page.status_code == 200
    return form_inputs(page)


def submit(client, address, **values):
    response = client.post(address, {**open_form(client, address), **values})
    assert response.status_code == 302, response.context["form"].errors
    return response


@pytest.fixture
def ongoing(make_audit, sup, aud):
    audit = make_audit(auditors=[aud])
    for person in (sup, aud):
        go(
            services.state_independence,
            person,
            audit,
            reason="The work selected is outside my responsibilities.",
        )
    services.save_settings(
        actor=sup, expected_revision=0, action_classes="Major", other_classes="Observation"
    )
    return go(services.start, sup, audit, reason="The audit team is ready to begin.")


@pytest.fixture
def linked(ongoing, sup):
    finding = record(ongoing, sup)
    nc = go(
        services.open_nonconformance,
        sup,
        ongoing,
        finding=finding,
        title="Synthetic receiving record",
        description="The label check needs a second review.",
        severity="minor",
        reason="Investigate the finding.",
    )
    return finding, nc, services.live_links(finding).get()


@pytest.mark.parametrize("route", ["question-answer", "question-edit"])
def test_removed_question_keeps_the_other_browsers_typing(ongoing, sup, aud, route):
    (question,) = go(
        services.add_questions,
        sup,
        ongoing,
        questions="Check the label?",
        reason="Cover the planned checks.",
    )
    first, second = browser(aud), browser(sup)
    address = url(route, ongoing.pk, question.pk)
    drawn = open_form(first, address)
    submit(second, url("question-remove", ongoing.pk, question.pk))
    typed = "Check three synthetic examples"
    values = (
        {"answer": Answer.OBSERVATION, "note": typed}
        if route == "question-answer"
        else {
            "text": typed,
            "reference": "SOP-TEST-2",
        }
    )
    response = first.post(address, {**drawn, **values})
    assert fresh(question).removed_at is not None
    assert response.status_code == 200, "The open form should return with the auditor's typing"
    assert typed in main(response)
    assert services.STALE in main(response) or "This question was removed." in main(response)


def test_removed_link_keeps_the_other_browsers_reason(ongoing, sup, manager, linked):
    finding, _, link = linked
    first, second = browser(manager), browser(sup)
    address = url("finding-unlink", ongoing.pk, finding.pk, link.pk)
    drawn = open_form(first, address)
    submit(second, address, reason="Replaced by the review of batch B.")
    reason = "The two reviews concern different batches."
    response = first.post(address, {**drawn, "reason": reason})
    assert fresh(link).removal_reason == "Replaced by the review of batch B."
    assert response.status_code == 200, "The open form should return with the manager's reason"
    assert reason in main(response)
    assert services.STALE in main(response) or "no longer linked" in main(response)


def test_new_finding_keeps_or_rechecks_action_requirement_chosen_on_the_form(ongoing, sup, aud):
    auditor, supervisor = browser(aud), browser(sup)
    address = url("finding-add", ongoing.pk)
    page = auditor.get(address)
    assert page.status_code == 200
    choices = dict(page.context["form"].fields["finding_class"].choices)
    # Adopted: the form's values name the list each class was chosen from (services.class_choice).
    assert ("1:Major", "Major") in choices["Needs corrective action"]
    submit(supervisor, url("classes"), action_classes="", other_classes="Observation\nMajor")
    response = auditor.post(
        address,
        {
            **form_inputs(page),
            "statement": "Three example records lack a second check.",
            "finding_class": "1:Major",
            "requirement": "SOP-REVIEW-2",
            "evidence": "Example A, B and C",
            "respond_by": tomorrow().isoformat(),
        },
    )
    # Either preserve the selected meaning or ask the auditor to review the new one.
    saved = list(Finding.objects.filter(audit=ongoing).values_list("needs_action", flat=True))
    if response.status_code == 200:
        assert saved == []
        assert response.context["form"].errors
    else:
        assert response.status_code == 302
        assert saved == [True], "The displayed class required corrective action"


@pytest.mark.parametrize("plan_change", ["lead", "team", "auditors"])
def test_answer_open_before_plan_change_keeps_note_and_saves_nothing(
    ongoing, sup, aud, plan_change
):
    (question,) = go(
        services.add_questions,
        sup,
        ongoing,
        questions="Check the example sheet?",
        reason="Cover the planned checks.",
    )
    first, second = browser(aud), browser(sup)
    address = url("question-answer", ongoing.pk, question.pk)
    drawn = open_form(first, address)
    plan_url = url("plan", ongoing.pk)
    form = second.get(plan_url).context["form"]
    posted = {field.name: field.value() for field in form if field.value() is not None}
    if plan_change == "lead":
        posted.update(lead=aud.pk, auditors=[sup.pk])
    elif plan_change == "team":
        posted["team"] = Team.objects.create(name="Sample reception", slug="sample-reception").pk
    else:
        posted["auditors"] = []
    posted["reason"] = "Revision after the scheduled handover."
    assert second.post(plan_url, posted).status_code == 302
    note = "A second operator observed the handover."
    response = first.post(address, {**drawn, "answer": Answer.OBSERVATION, "note": note})
    assert response.status_code == 200
    assert services.STALE in main(response) and note in main(response)
    assert fresh(question).answer == ""


@pytest.mark.parametrize("changed", ["answer", "finding", "manager-name", "team-name"])
def test_report_open_before_a_change_requests_review_and_keeps_the_summary(
    ongoing, sup, aud, manager, team, changed
):
    (question,) = go(
        services.add_questions,
        sup,
        ongoing,
        questions="Check the example sheet?",
        reason="Cover the planned checks.",
    )
    go(
        services.answer_question,
        aud,
        ongoing,
        question=question,
        answer=Answer.CONFORMING,
        reason="Record the outcome of the inspection.",
    )
    first, second = browser(sup), browser(aud)
    address = url("report-prepare", ongoing.pk)
    drawn = open_form(first, address)
    if changed == "answer":
        submit(
            second,
            url("question-answer", ongoing.pk, question.pk),
            answer=Answer.OBSERVATION,
            note="Handover recorded on sheet B.",
        )
    elif changed == "finding":
        submit(
            second,
            url("finding-add", ongoing.pk),
            finding_class="0:Observation",
            statement="Handover could be clearer.",
            requirement="SOP-2",
            evidence="Sheet B",
        )
    elif changed == "manager-name":
        manager.first_name = "Renamed manager"
        manager.save(update_fields=["first_name"])
    else:
        team.name = "Updated receiving team"
        team.save(update_fields=["name"])
    summary = "Reviewed the receiving checklist."
    refused = first.post(address, {**drawn, "summary": summary})
    assert refused.status_code == 200
    assert refused.context["form"].errors
    assert refused.context["form"]["summary"].value() == summary
    assert fresh(ongoing).status == AuditStatus.IN_PROGRESS
    assert not SignOff.objects.filter(
        record_type=services.SIGNED_RECORD, record_id=ongoing.pk
    ).exists()
    submit(first, address, summary=summary)
    assert services.prepared(fresh(ongoing))


def test_manager_replacement_between_reading_and_acknowledgement(ongoing, sup, manager, tech):
    prepare_and_sign(sup, ongoing, summary="Review complete.")
    first, second = browser(manager), browser(sup)
    address = url("acknowledge", ongoing.pk)
    drawn = open_form(first, address)
    submit(second, url("manager", ongoing.pk), manager=tech.pk, reason="Planned handover.")
    refused = first.post(
        address, {**drawn, "confirm_username": manager.username, "confirm_password": PASSWORD}
    )
    assert refused.status_code == 200 and refused.context["refused"] == services.STALE
    assert fresh(ongoing).acknowledgement_sign_off_id is None
    submit(browser(tech), address, confirm_username=tech.username, confirm_password=PASSWORD)
    signed = SignOff.objects.get(pk=fresh(ongoing).acknowledgement_sign_off_id)
    assert signed.signed_by_id == tech.pk


def test_report_signed_while_an_auditor_edits_a_finding(ongoing, sup, sup2, aud):
    finding = record(ongoing, aud)
    first, second = browser(aud), browser(sup)
    address = url("finding-edit", ongoing.pk, finding.pk)
    drawn = open_form(first, address)
    submit(second, url("report-prepare", ongoing.pk), summary="Review complete.")
    submit(
        browser(sup2),
        url("report", ongoing.pk),
        confirm_username=sup2.username,
        confirm_password=PASSWORD,
    )
    response = first.post(
        address,
        {
            **drawn,
            "statement": "Rechecked",
            "evidence": "Another synthetic observation",
            "requirement": finding.requirement,
            "finding_class": finding.finding_class,
        },
    )
    assert response.status_code == 200 and services.STALE in main(response)
    assert "Another synthetic observation" in main(response)
    assert fresh(finding).evidence == finding.evidence


def test_finding_closed_while_manager_prepares_follow_up(ongoing, sup, manager):
    finding = record(ongoing, sup)
    prepare_and_sign(sup, ongoing, summary="Review complete.")
    first, second = browser(manager), browser(sup)
    address = url("finding-nc", ongoing.pk, finding.pk)
    drawn = open_form(first, address)
    submit(second, url("finding-close", ongoing.pk, finding.pk), note="Rechecked sheet C.")
    response = first.post(
        address,
        {**drawn, "title": "Follow-up", "description": "Recheck sheet C.", "severity": "minor"},
    )
    assert response.status_code == 200 and services.STALE in main(response)
    assert "Recheck sheet C." in main(response) and not services.live_links(finding).exists()


@pytest.mark.parametrize("record_type", ["nonconformance", "capa"])
def test_audit_detail_omits_links_to_a_switched_off_module(ongoing, sup, admin, record_type):
    finding = record(ongoing, sup)
    if record_type == "nonconformance":
        other = go(
            services.open_nonconformance,
            sup,
            ongoing,
            finding=finding,
            title="Test receiving record",
            description="A second check.",
            severity="minor",
            reason="Investigate the finding.",
        )
        target = reverse("nonconformance:detail", args=[other.pk])
    else:
        other = go(
            services.open_capa,
            sup,
            ongoing,
            finding=finding,
            title="Test receiving plan",
            problem="A second check.",
            reason="Plan corrective action.",
        )
        target = reverse("nonconformance:capa-detail", args=[other.pk])
    client = browser(sup)
    detail = url("detail", ongoing.pk)
    href = f'href="{target}"'
    assert href in main(client.get(detail))
    modules.set_enabled(
        actor=admin,
        key="nonconformance",
        enabled=False,
        expected_revision=1,
        reason="Scheduled demonstration change.",
    )
    page = client.get(detail)
    assert page.status_code == 200 and client.get(target).status_code == 404
    assert href not in main(page), f"The audit still links to {target} while its module is off"


def test_withdraw_form_explains_that_withdrawn_findings_remain_in_signed_report(ongoing, sup):
    finding = record(ongoing, sup)
    client = browser(sup)
    address = url("finding-withdraw", ongoing.pk, finding.pk)
    confirmation = client.get(address)
    assert confirmation.status_code == 200
    message = confirmation.context["notes"]
    submit(client, address, reason="Duplicate of another example.")
    report = client.get(url("report-prepare", ongoing.pk))
    assert "Withdrawn before the report" in main(report)
    assert report.context["facts"]["withdrawn"][0]["statement"] == finding.statement
    assert not any("not part of the report." in note for note in message), message
