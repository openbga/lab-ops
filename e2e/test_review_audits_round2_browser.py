"""Auditor and manager journeys around the first round's fixes, on the synthetic lab."""

import re

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from test_review_audits_round1_browser import audit_url, change, review_report, show_help

from accounts.models import User
from internal_audits import services
from internal_audits.models import Answer, Audit, AuditStatus, FindingLink

pytestmark = pytest.mark.django_db(transaction=True)


def add_observation(audit, lead, statement):
    return change(
        audit,
        services.record_finding,
        lead,
        statement=statement,
        finding_class="Observation",
        class_rule=False,  # Adopted: the rule as the form offered it, apart from the name
        requirement="SYN-QA-07",
        evidence="Synthetic shift log checked.",
        reason="Document the inspection evidence.",
    )


def finish_checklist(audit, lead):
    for question in services.live_questions(audit).filter(answer=""):
        change(
            audit,
            services.answer_question,
            lead,
            question=question,
            answer=Answer.CONFORMING,
            reason="Record the outcome of the inspection.",
        )


@pytest.fixture
def ready(demo):
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    lead = User.objects.get(username="demo_supervisor")
    another = add_observation(audit, lead, "An entry appeared to be missing.")
    change(
        audit,
        services.withdraw_finding,
        lead,
        finding=another,
        reason="The entry is on the reverse of the synthetic log.",
    )
    finish_checklist(audit, lead)
    audit.refresh_from_db()
    return audit, lead


def preview(page, demo, ready, route):
    audit, lead = ready
    signer = review_report(audit, lead, demo, route)
    sign_in(page, signer.username, demo.password)
    page.goto(audit_url(route, audit))
    facts = services.report_facts(audit)
    shown = page.get_by_role("group", name="What you sign")
    expect(shown).to_be_visible()
    return facts, shown


@pytest.mark.parametrize("route", ["report", "acknowledge"])
def test_signer_can_match_each_answer_recording_and_withdrawal_to_its_author_and_time(
    page, demo, ready, route
):
    facts, shown = preview(page, demo, ready, route)
    assert facts["questions"] and facts["findings"] and facts["withdrawn"]
    for question in facts["questions"]:
        row = shown.get_by_role("listitem").filter(has_text=question["text"])
        expect(row).to_contain_text(question["by"]["name"])
        expect(row).to_contain_text(question["at"])
    for finding in facts["findings"]:
        row = shown.locator("dl").filter(has_text=finding["code"])
        expect(row).to_contain_text(finding["by"]["name"])
        expect(row).to_contain_text(finding["at"])
    for finding in facts["withdrawn"]:
        row = shown.get_by_role("listitem").filter(has_text=finding["code"])
        expect(row).to_contain_text(finding["reason"])
        expect(row).to_contain_text(finding["by"]["name"])
        expect(row).to_contain_text(finding["at"])


@pytest.mark.parametrize("route", ["report", "acknowledge"])
def test_signer_sees_when_the_audit_started(page, demo, ready, route):
    facts, shown = preview(page, demo, ready, route)
    start = facts["audit"]["started_at"]
    assert start
    # Allow either the ISO presentation used for the other steps or a localized <time>.
    visible_times = shown.locator("time:visible").evaluate_all(
        "times => times.map(node => node.dateTime)"
    )
    assert start in shown.inner_text() or start in visible_times, (
        f"The audit start time {start} is signed but absent from What you sign."
    )


def test_start_audits_common_tasks_allow_an_empty_checklist(page, demo):
    audit = Audit.objects.get(status=AuditStatus.PLANNED)
    lead = User.objects.get(username="demo_supervisor")
    for question in services.live_questions(audit):
        change(
            audit,
            services.remove_question,
            lead,
            question=question,
            reason="Outside the revised scope.",
        )
    sign_in(page, lead.username, demo.password)
    page.goto(audit_url("start", audit))
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    panel = show_help(page, "start")
    tasks = panel.get_by_role("region", name="Common tasks").inner_text()
    panel.get_by_role("button", name="Close documentation").click()
    field(dialog, "Reason").fill("The audit team is ready to begin.")
    dialog.get_by_role("button", name="Start audit", exact=True).click()
    expect(dialog).to_be_hidden()
    change(audit, services.state_independence, lead, reason="Reviewed another team member's work.")
    signer = review_report(audit, lead, demo, "report")
    page.context.clear_cookies()
    sign_in(page, signer.username, demo.password)
    page.goto(audit_url("report", audit))
    expect(dialog.get_by_role("group", name="What you sign")).to_contain_text("No questions.")
    expect(dialog.get_by_role("button", name="Sign report", exact=True)).to_be_enabled()
    assert "both are needed to sign the report" not in tasks, (
        "Common tasks still says checklist questions are needed before signing."
    )


def test_old_question_and_link_bookmarks_return_to_the_audit_with_the_reason(page, demo):
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    lead = User.objects.get(username="demo_supervisor")
    question = services.live_questions(audit).filter(answer="").first()
    change(
        audit,
        services.remove_question,
        lead,
        question=question,
        reason="Outside the revised scope.",
    )
    sign_in(page, lead.username, demo.password)
    for route in ("question-answer", "question-edit", "question-remove"):
        page.goto(audit_url(route, audit, question))
        expect(page).to_have_url(re.compile(re.escape(audit_url("detail", audit)) + "$"))
        expect(page.get_by_text("This question was removed.", exact=True)).to_be_visible()

    finding = services.live_findings(audit).get()
    capa = change(
        audit,
        services.open_capa,
        lead,
        finding=finding,
        title="Review synthetic handover",
        problem="Two shift records were kept separately.",
        reason="Plan corrective action.",
    )
    link = FindingLink.objects.get(finding=finding, capa=capa)
    change(audit, services.withdraw_finding, lead, finding=finding, reason="Duplicate review.")
    page.goto(audit_url("detail", audit))
    panel = page.locator(f"#finding-{finding.number}")
    expect(panel.get_by_role("link", name=capa.number, exact=True)).to_be_visible()
    expect(panel.get_by_role("link", name=re.compile("^Link a record"))).to_have_count(0)
    panel.get_by_role("link", name=f"Remove {capa.number}").click()
    dialog = page.locator("#vr-form-dialog")
    field(dialog, "Reason").fill("Dedicated review already recorded.")
    dialog.get_by_role("button", name="Remove record").click()
    expect(dialog).to_be_hidden()
    expect(panel).to_contain_text("Dedicated review already recorded.")
    expect(panel.get_by_role("link", name=capa.number, exact=True)).to_have_count(0)

    page.goto(reverse("nonconformance:capa-detail", args=[capa.pk]))
    expect(page.get_by_role("region", name=re.compile("^Audit findings"))).to_have_count(0)
    page.goto(audit_url("finding-unlink", audit, finding, link))
    expect(page).to_have_url(re.compile(re.escape(audit_url("detail", audit)) + "$"))
    expect(
        page.get_by_text("This record is no longer linked to this finding.", exact=True)
    ).to_be_visible()


def test_sorted_finding_rows_expose_full_statements_and_status_in_both_themes(page, demo, view):
    lead = User.objects.get(username="demo_supervisor")
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    prefix = "The synthetic inspection log was checked against the dispatch manifest. " * 3
    long_findings = [
        add_observation(audit, lead, prefix + ending)
        for ending in (
            "Morning entry missing.",
            "Night entry missing.",
        )
    ]
    change(audit, services.withdraw_finding, lead, finding=long_findings[1], reason="Duplicate.")
    sign_in(page, lead.username, demo.password)
    page.goto(audit_url("finding-list") + "?show=any&sort=-code")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    table = page.get_by_role("table", name="Audit findings")
    code_links = table.locator("tbody th[scope=row] a")
    displayed = [
        tuple(int(value) for value in re.fullmatch(r"AUD-(\d+)-F(\d+)", code).groups())
        for code in code_links.all_text_contents()
    ]
    assert displayed == sorted(displayed, reverse=True)
    for finding, state in zip(long_findings, ("Open", "Withdrawn"), strict=True):
        code = f"{audit.number}-F{finding.number}"
        row = table.get_by_role("row").filter(has=page.get_by_role("link", name=code, exact=True))
        expect(row).to_contain_text(state)
        assert finding.statement in row.aria_snapshot(), code
        teaser = row.locator("[data-bs-original-title]").filter(has_text="…")
        teaser.focus()
        expect(page.get_by_role("tooltip")).to_have_text(finding.statement)
        teaser.blur()
        expect(page.get_by_role("tooltip")).to_have_count(0)
    assert page.evaluate("document.scrollingElement.scrollWidth") <= view.viewport["width"]


@pytest.mark.parametrize("route", ["finding-withdraw", "detail"])
def test_help_explains_removing_links_on_a_withdrawn_finding(page, demo, route):
    audit = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    lead = User.objects.get(username="demo_supervisor")
    finding = services.live_findings(audit).get()
    capa = change(
        audit,
        services.open_capa,
        lead,
        finding=finding,
        title="Check synthetic dispatch",
        problem="Two handover records described the same transfer.",
        reason="Plan corrective action.",
    )
    sign_in(page, lead.username, demo.password)
    if route == "finding-withdraw":
        page.goto(audit_url(route, audit, finding))
        expect(page.locator("#vr-form-dialog")).to_be_visible()
        section = "Rules"
        label = "Its links"
    else:
        page.goto(audit_url(route, audit))
        section = "Fields and actions"
        label = "Raise a nonconformance, Start a CAPA, Link a record, Remove"
    help_panel = show_help(page, route)
    help_panel.locator("summary").filter(has_text=section).click()
    entry = help_panel.locator("dt").filter(has_text=re.compile(rf"^{re.escape(label)}$"))
    rule = entry.locator("xpath=ancestor-or-self::dt/following-sibling::dd[1]").inner_text()
    help_panel.get_by_role("button", name="Close documentation").click()
    change(audit, services.withdraw_finding, lead, finding=finding, reason="Duplicate review.")
    page.goto(audit_url("detail", audit))
    found = page.locator(f"#finding-{finding.number}")
    expect(found.get_by_role("link", name=capa.number, exact=True)).to_be_visible()
    expect(found.get_by_role("link", name=f"Remove {capa.number}", exact=True)).to_be_visible()
    assert "withdrawn" in rule.lower() and "no longer lists" not in rule.lower(), (
        f"{route} help describes the link differently from the withdrawn finding: {rule}"
    )
