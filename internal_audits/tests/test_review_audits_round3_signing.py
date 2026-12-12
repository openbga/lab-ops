"""The start time in the two signing previews, their help and the stored signatures."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from core import signoffs
from core.models import SignOff
from core.page_docs import documentation_for_route
from internal_audits import services
from internal_audits.tests.conftest import PASSWORD, fresh, go, prepare_and_sign, tomorrow
from internal_audits.tests.test_pages import form_inputs, main, url
from internal_audits.tests.test_review_audits_round1_forms import browser
from internal_audits.tests.test_review_audits_round1_rules import finding_data, save_classes
from nonconformance.seed import happened_at

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("hour", [5, 6], ids=["first-0130", "second-0130"])
def test_two_signers_see_and_sign_the_same_utc_start_in_a_repeated_local_hour(
    make_audit, sup, sup2, manager, hour
):
    instant = datetime(2026, 11, 1, hour, 30, 12, tzinfo=UTC)
    assert instant.astimezone(ZoneInfo("America/New_York")).hour == 1
    approver_client, manager_client = browser(sup2), browser(manager)
    audit = make_audit()
    with happened_at(instant):
        audit = go(services.start, sup, audit, reason="The audit team is ready to begin.")
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(
        services.prepare_report,
        sup,
        audit,
        summary="Handover records reviewed.",
        reason="The team has completed its review.",
    )
    expected = instant.isoformat(timespec="seconds")
    for stage, client, zone in (
        ("report", approver_client, "America/New_York"),
        ("acknowledge", manager_client, "Pacific/Honolulu"),
    ):
        address = url(stage, audit.pk)
        with timezone.override(zone):
            page = client.get(address)
            assert page.status_code == 200
            assert f"<dt>Started</dt><dd>{expected}</dd>" in main(page)
            fields = {
                **form_inputs(page),
                "confirm_username": page.wsgi_request.user.username,
                "confirm_password": PASSWORD,
            }
            assert client.post(address, fields).status_code == 302
    audit = fresh(audit)
    for pk in (audit.report_sign_off_id, audit.acknowledgement_sign_off_id):
        signature = SignOff.objects.get(pk=pk)
        assert signoffs.intact(signature)
        assert signoffs.signed(signature)["record"]["audit"]["started_at"] == expected


@pytest.mark.parametrize("stage", ["report", "acknowledge"])
def test_what_you_sign_help_lists_the_actual_start_shown_in_the_preview(
    make_audit, sup, sup2, manager, stage
):
    audit = make_audit()
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    if stage == "acknowledge":
        prepare_and_sign(sup, audit, summary="Handover records reviewed.")
    else:
        go(
            services.prepare_report,
            sup,
            audit,
            summary="Handover records reviewed.",
            reason="The team has completed its review.",
        )
    client = browser(manager if stage == "acknowledge" else sup2)
    page = client.get(url(stage, audit.pk))
    assert page.status_code == 200
    assert "<dt>Started</dt>" in main(page)
    help_doc = documentation_for_route(page.resolver_match.view_name)
    section = next(item for item in help_doc["sections"] if item["title"] == "What you sign")
    reference = " ".join(
        [*section.get("paragraphs", [])]
        + [f"{item['label']} {item['description']}" for item in section["items"]]
    )
    assert "start" in reference.lower(), f"{stage} signing help omits the displayed Started field"


def test_both_signatures_keep_the_rule_chosen_for_each_finding_with_the_same_class(
    make_audit, sup, manager
):
    audit = make_audit()
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    save_classes(sup, 0, other="Observation")
    lead = browser(sup)
    address = url("finding-add", audit.pk)
    due = tomorrow().isoformat()

    for needs_action, group, date in (
        (False, "Needs no corrective action", ""),
        (True, "Needs corrective action", due),
    ):
        if needs_action:
            save_classes(sup, 1, action="Observation")
        page = lead.get(address)
        choices = dict(page.context["form"].fields["finding_class"].choices)
        (option,) = choices[group]
        assert option[1] == "Observation"
        fields = finding_data(finding_class=option[0], respond_by=date)
        assert lead.post(address, {**form_inputs(page), **fields}).status_code == 302

    prepare_and_sign(sup, audit, summary="Reviewed both observations.")
    go(services.acknowledge, manager, audit, reason="I have reviewed the approved report.")
    audit = fresh(audit)
    for pk in (audit.report_sign_off_id, audit.acknowledgement_sign_off_id):
        signature = SignOff.objects.get(pk=pk)
        assert signoffs.intact(signature)
        findings = signoffs.signed(signature)["record"]["findings"]
        assert [(row["class"], row["needs_action"], row["respond_by"]) for row in findings] == [
            ("Observation", False, ""),
            ("Observation", True, due),
        ]
    historical, current = audit.findings.order_by("number")
    assert not services.finding_close_refusal(audit, historical)
    assert "its class needs corrective action" in services.finding_close_refusal(audit, current)
