"""Independent browser regression checks for the CAPA record and its operator forms."""

import pytest
from django.urls import reverse
from helpers import contrast_failures, sign_in, theme_samples
from playwright.sync_api import expect
from test_capa import COURIER, SEAL, capa_named
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def address(name, *args):
    return reverse(f"nonconformance:{name}", args=args)


@pytest.fixture
def supervisor(page, demo):
    from accounts.models import User

    sign_in(page, "demo_supervisor", demo.password)
    return User.objects.get(username="demo_supervisor")


def apply_to(record, change, actor, **fields):
    record.refresh_from_db()
    return change(actor=actor, capa=record, expected_revision=record.revision, **fields)


def check_day_today(record, actor):
    """The demonstration's courier CAPA plans its check for a later day: plan it from today
    (a change to an approved plan: a reason, a new approval) so that it can be recorded now."""
    from django.utils import timezone

    from nonconformance import capa_services as service

    apply_to(
        record,
        service.plan_check,
        record.owner,
        check_plan=record.check_plan,
        check_from=timezone.localdate(),
        reason="The check can be done now.",
    )
    apply_to(record, service.submit_plan, actor, note="The proposed plan is ready for review.")
    apply_to(record, service.approve_plan, actor, reason="The proposed actions address the cause.")


def finish_open_actions(record, actor):
    from nonconformance import capa_services as service

    for action in record.actions.filter(state="open"):
        apply_to(
            record, service.finish_action, record.owner, action=action, note="Completion checked."
        )
    for action in record.actions.filter(state="done"):
        apply_to(
            record, service.verify_action, actor, action=action, result="verified", note="Seen."
        )


def check_surface(target, view, name, problems):
    expect(target.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    problems.extend(f"{name}: {issue}" for issue in contrast_failures(theme_samples(target)))
    if view.phone:
        check(target, name, problems)
    else:
        assert target.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"], (
            name
        )


def test_all_capa_page_states_and_form_surfaces(page, browser, view, supervisor, live_server):
    from nonconformance import capa_services as service

    draft, approved = capa_named(SEAL), capa_named(COURIER)
    open_record = service.raise_capa(
        actor=supervisor, title="Review example", problem="Check the label feed.", origin="trend"
    )
    link = draft.nonconformance_links.get(removed_at__isnull=True)
    nc = link.nonconformance
    action = draft.actions.first()
    open_action = approved.actions.filter(state="open").first()
    issues = []

    def display(name, *args):
        url = address(name, *args)
        assert page.goto(url).status == 200
        check_surface(page, view, name, issues)

    def detail(record, state):
        display("capa-detail", record.pk)
        expect(page.locator(".vr-page-meta")).to_contain_text(state)
        for heading in ("plan-heading", "approvals-heading", "history-heading"):
            expect(page.locator(f"#{heading}")).to_be_visible()

    with browser.new_context(
        base_url=live_server.url,
        java_script_enabled=False,
        storage_state=page.context.storage_state(),
        viewport=view.viewport,
        color_scheme=view.theme,
    ) as plain_context:
        plain = plain_context.new_page()

        def form(name, *args):
            url = address(name, *args)
            assert page.goto(url).status == 200, name
            dialog = page.locator("#vr-form-dialog")
            expect(dialog).to_be_visible()
            expect(dialog.locator("form[method=post] button[type=submit]").last).to_be_visible()
            check_surface(page, view, f"{name} dialog", issues)
            assert plain.goto(url).status == 200, name
            main = plain.get_by_role("main")
            expect(main.get_by_role("heading", level=1)).to_be_visible()
            expect(main.locator("form[method=post] button[type=submit]").last).to_be_visible()
            assert (
                plain.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
            ), name

        for name in ("capa-list", "capa-action-list", "capa-settings"):
            display(name)
        display("detail", nc.pk)
        expect(page.locator("#capa-heading")).to_be_visible()
        detail(open_record, "Open")
        detail(draft, "Investigating")
        form("capa-create")
        for name in ("capa-from-nc", "capa-decision"):
            form(name, nc.pk)
        for name in (
            "capa-edit",
            "capa-owner",
            "capa-status",
            "capa-investigation",
            "capa-link",
            "capa-action-add",
            "capa-submit",
        ):
            form(name, draft.pk)
        form("capa-unlink", draft.pk, link.pk)
        for name in ("capa-action-edit", "capa-action-remove"):
            form(name, draft.pk, action.pk)
        apply_to(
            draft, service.submit_plan, supervisor, note="The proposed plan is ready for review."
        )
        detail(draft, "Plan approval")
        for name in ("capa-approve", "capa-reject", "capa-return"):
            form(name, draft.pk)
        detail(approved, "Implementing")
        form("capa-action-done", approved.pk, open_action.pk)
        finish_open_actions(approved, supervisor)
        check_day_today(approved, supervisor)
        apply_to(
            approved,
            service.change_status,
            supervisor,
            reason="Move to the next stage of the investigation.",
            status="effectiveness_check",
        )
        detail(approved, "Effectiveness check")
        form("capa-effectiveness", approved.pk)
        apply_to(
            approved,
            service.record_effectiveness,
            approved.owner,
            result="effective",
            note="Checked.",
        )
        form("capa-close", approved.pk)
        apply_to(approved, service.close, supervisor, note="Reviewed.")
        detail(approved, "Closed")
        form("capa-reopen", approved.pk)
    assert not issues, "\n".join(issues)
    assert page.console_errors == []


def test_each_record_dialog_names_the_object_being_changed(page, supervisor):
    from nonconformance import capa_services as service

    draft, approved = capa_named(SEAL), capa_named(COURIER)
    link = draft.nonconformance_links.get(removed_at__isnull=True)
    nc = link.nonconformance
    action = draft.actions.first()
    open_action = approved.actions.filter(state="open").first()
    missing = []

    def check_dialog(name, labels, *args):
        page.goto(address(name, *args))
        dialog = page.locator("#vr-form-dialog")
        expect(dialog.locator("form[method=post] button[type=submit]").last).to_be_visible()
        visible = dialog.inner_text()
        field_values = dialog.locator("input:visible, textarea:visible").evaluate_all(
            "controls => controls.map(control => control.value)"
        )
        if not any(label in visible or label in field_values for label in labels):
            missing.append(name)

    capa = (draft.number, draft.title)
    nc_names = (nc.number, nc.title)
    for name in ("capa-from-nc", "capa-decision"):
        check_dialog(name, nc_names, nc.pk)
    for name in (
        "capa-edit",
        "capa-owner",
        "capa-status",
        "capa-investigation",
        "capa-link",
        "capa-action-add",
        "capa-submit",
    ):
        check_dialog(name, capa, draft.pk)
    check_dialog("capa-unlink", nc_names, draft.pk, link.pk)
    for name in ("capa-action-edit", "capa-action-remove"):
        check_dialog(name, (action.description,), draft.pk, action.pk)
    apply_to(draft, service.submit_plan, supervisor, note="The proposed plan is ready for review.")
    for name in ("capa-approve", "capa-reject", "capa-return"):
        check_dialog(name, capa, draft.pk)
    check_dialog("capa-action-done", (open_action.description,), approved.pk, open_action.pk)
    capa = (approved.number, approved.title)
    finish_open_actions(approved, supervisor)
    check_day_today(approved, supervisor)
    apply_to(
        approved,
        service.change_status,
        supervisor,
        reason="Move to the next stage of the investigation.",
        status="effectiveness_check",
    )
    check_dialog("capa-effectiveness", capa, approved.pk)
    apply_to(
        approved, service.record_effectiveness, approved.owner, result="effective", note="Checked."
    )
    check_dialog("capa-close", capa, approved.pk)
    apply_to(approved, service.close, supervisor, note="Reviewed.")
    check_dialog("capa-reopen", capa, approved.pk)
    assert not missing, f"Dialogs without their target record: {', '.join(missing)}"


def test_the_record_explains_when_the_waiting_plan_cannot_be_signed(page, supervisor):
    from nonconformance import capa_services as service

    record = capa_named(SEAL)
    apply_to(record, service.submit_plan, supervisor, note="The proposed plan is ready for review.")
    apply_to(
        record,
        service.record_investigation,
        supervisor,
        reason="Record the findings of the review.",
        extent=record.extent,
        risk_level=record.risk_level,
        risk_reasoning=record.risk_reasoning,
        root_cause="",
        root_cause_method=record.root_cause_method,
    )
    page.goto(address("capa-detail", record.pk))
    expect(page.locator(".vr-page-meta")).to_contain_text("Plan approval")
    expect(page.get_by_role("link", name="Approve plan", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Approve plan", exact=True)).to_be_disabled()
    expect(page.get_by_text("Its root cause is no longer recorded", exact=False)).to_be_visible()


def test_the_read_only_method_list_fits_a_phone_with_an_eighty_character_code(page, demo):
    from accounts.models import User
    from nonconformance import capa_services as service

    levels = service.current_settings()
    method = "Method" + "M" * 74
    service.save_settings(
        reason="Align the lists with the revised procedure.",
        actor=User.objects.get(username="demo_supervisor"),
        expected_revision=levels.revision,
        risk_levels="\n".join(levels.risk_levels),
        root_cause_methods=method,
    )
    sign_in(page, "demo_technical", demo.password)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(address("capa-settings"))
    item = page.get_by_text(method, exact=True)
    expect(item).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    right = item.evaluate("""el => {
        const text = document.createRange();
        text.selectNodeContents(el);
        return Math.max(...Array.from(text.getClientRects(), rect => rect.right));
    }""")
    assert right <= 390, f"The method name ends at {right:.0f}px on a 390px screen."
