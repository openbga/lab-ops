"""CAPA action verification and extension records on the supported browser surfaces."""

import re

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from signing_helpers import fill_signature
from test_capa import dialog_of, plan_row, sign_in_fresh
from test_capa_verification import (
    FIRST,
    GRANT,
    SECOND,
    SIZES,
    VERIFIED,
    action_list_rows,
    extension_row,
    iso,
    open_plan,
    use,
)
from test_capa_verification import plan as plan
from test_phone_layout import check, open_filter_sheet

pytestmark = pytest.mark.django_db(transaction=True)


def check_surface(page, view, name, problems):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    if view.phone:
        check(page, name, problems)
    else:
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name


def finish_first(plan):
    from nonconformance import capa_services

    action = plan.actions.get(description=FIRST)
    capa_services.finish_action(
        actor=action.owner,
        capa=plan,
        action=action,
        expected_revision=plan.revision,
        note="Synthetic printer log reviewed.",
    )
    return action


def show_action_queue(page, view, label):
    page.goto(reverse("nonconformance:capa-action-list"))
    toolbar = open_filter_sheet(page) if view.phone else page
    pick(field(toolbar, "Show"), label=label)
    toolbar.get_by_role("button", name="Apply", exact=True).click()
    return page.locator("table.vr-table tbody tr")


def test_verification_and_extension_surfaces(page, view, demo, plan):
    """Use the dialogs in both themes, including both queues and their exit states."""
    finish_first(plan)
    problems = []
    sign_in(page, "demo_supervisor", demo.password)

    waiting = show_action_queue(page, view, "To verify")
    expect(waiting.filter(has_text=FIRST)).to_have_count(1)
    expect(waiting.filter(has_text=SECOND)).to_have_count(0)
    check_surface(page, view, "To verify list", problems)
    waiting.filter(has_text=FIRST).get_by_role("link", name=plan.number).click()
    expect(plan_row(page, FIRST)).to_contain_text("Done, to verify")
    expect(page.get_by_text("No requests for more time", exact=True)).to_be_visible()
    check_surface(page, view, "Plan and empty More time panel", problems)

    use(plan_row(page, FIRST), "Verify")
    dialog = dialog_of(page)
    expect(dialog).to_contain_text("Synthetic printer log reviewed.")
    expect(dialog.get_by_label(VERIFIED, exact=True)).to_be_visible()
    check_surface(page, view, "Verify dialog", problems)
    dialog.locator("[name=note]").fill("Checked the completed work.")
    dialog.get_by_label(VERIFIED, exact=True).check()
    fill_signature(dialog, "demo_supervisor", demo.password)
    dialog.get_by_role("button", name="Record verification", exact=True).click()
    expect(plan_row(page, FIRST).get_by_text("Verified", exact=True)).to_be_visible()
    expect(action_list_rows(page, "verify").filter(has_text=FIRST)).to_have_count(0)

    sign_in_fresh(page, "demo_technical", demo)
    open_plan(page, plan)
    use(plan_row(page, SECOND), "Ask for more time")
    dialog = dialog_of(page)
    expect(field(dialog, "Reason")).to_be_visible()
    check_surface(page, view, "Ask dialog", problems)
    field(dialog, "New due date").fill(iso(40))
    field(dialog, "Reason").fill("Synthetic printer shipment rescheduled.")
    dialog.get_by_role("button", name="Ask for more time", exact=True).click()
    expect(extension_row(page, SECOND)).to_contain_text("Waiting for a decision")
    check_surface(page, view, "Plan and waiting request", problems)

    sign_in_fresh(page, "demo_supervisor", demo)
    waiting = show_action_queue(page, view, "More time asked")
    expect(waiting.filter(has_text=SECOND)).to_have_count(1)
    expect(waiting.filter(has_text=FIRST)).to_have_count(0)
    check_surface(page, view, "More time asked list", problems)
    waiting.filter(has_text=SECOND).get_by_role("link", name=plan.number).click()
    decision_link = extension_row(page, SECOND).get_by_role("link", name="Decide", exact=True)
    decision_link.click()
    dialog = dialog_of(page)
    expect(dialog).to_contain_text("Synthetic printer shipment rescheduled.")
    check_surface(page, view, "Decide dialog", problems)
    dialog.locator("[name=note]").fill("Allow time for the printer to arrive.")
    dialog.get_by_label(GRANT, exact=True).check()
    dialog.get_by_role("button", name="Record decision", exact=True).click()
    expect(extension_row(page, SECOND)).to_contain_text("Granted")
    expect(plan_row(page, SECOND)).to_contain_text("Extended 1 time")
    expect(action_list_rows(page, "extension").filter(has_text=SECOND)).to_have_count(0)
    assert not page.console_errors
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("size", SIZES)
def test_three_full_pages_save_without_script(browser, live_server, demo, plan, size):
    finished = finish_first(plan)
    open_action = plan.actions.get(description=SECOND)
    with browser.new_context(
        base_url=live_server.url, java_script_enabled=False, viewport=size
    ) as context:
        page = context.new_page()
        sign_in(page, "demo_technical", demo.password)
        page.goto(reverse("nonconformance:capa-action-extend", args=(plan.pk, open_action.pk)))
        expect(page.get_by_role("heading", level=1)).to_contain_text("Ask for more time")
        expect(page.locator("#vr-form-dialog")).to_be_hidden()
        field(page, "New due date").fill(iso(40))
        field(page, "Reason").fill("Synthetic printer shipment rescheduled.")
        page.get_by_role("button", name="Ask for more time", exact=True).click()
        expect(extension_row(page, SECOND)).to_contain_text("Waiting for a decision")

        sign_in_fresh(page, "demo_supervisor", demo)
        open_plan(page, plan)
        extension_row(page, SECOND).get_by_role("link", name="Decide", exact=True).click()
        expect(page.get_by_role("heading", level=1)).to_contain_text("Decide on more time")
        expect(page.locator("#vr-form-dialog")).to_be_hidden()
        page.locator("[name=note]").fill("Allow time for the printer to arrive.")
        page.get_by_label(GRANT, exact=True).check()
        page.get_by_role("button", name="Record decision", exact=True).click()
        expect(extension_row(page, SECOND)).to_contain_text("Granted")
        expect(plan_row(page, SECOND)).to_contain_text("Extended 1 time")

        row = plan_row(page, finished.description)
        row.get_by_role("link", name="Verify", exact=True).click()
        expect(page.get_by_role("heading", level=1)).to_contain_text("Verify action")
        expect(page.locator("#vr-form-dialog")).to_be_hidden()
        page.locator("[name=note]").fill("Checked the completed work.")
        page.get_by_label(VERIFIED, exact=True).check()
        fill_signature(page, "demo_supervisor", demo.password)
        page.get_by_role("button", name="Record verification", exact=True).click()
        expect(row.get_by_text("Verified", exact=True)).to_be_visible()


@pytest.mark.parametrize("label", ["Mark done", "Ask for more time"])
def test_assignee_can_reach_open_action_form_without_script(
    browser, live_server, demo, plan, label
):
    """The assignee can follow the Plan row to each documented full-page form."""
    with browser.new_context(base_url=live_server.url, java_script_enabled=False) as context:
        page = context.new_page()
        sign_in(page, "demo_technical", demo.password)
        open_plan(page, plan)
        row = plan_row(page, FIRST)
        menu = row.get_by_role("button", name=re.compile("^Actions"))
        if menu.is_visible():
            menu.click()
        link = row.get_by_role("link", name=label, exact=True)
        expect(link).to_be_visible()
        link.click()
        expect(page.get_by_role("heading", level=1)).to_contain_text(label)


def test_direct_form_urls_in_both_themes(page, view, demo, plan):
    """Direct URLs with the dialog enhancement available, then with only that asset unavailable."""
    from nonconformance.models import CapaActionExtension, ExtensionState

    finished = finish_first(plan)
    open_action = plan.actions.get(description=SECOND)
    waiting = CapaActionExtension.objects.get(state=ExtensionState.ASKED)
    forms = [
        (
            reverse("nonconformance:capa-action-verify", args=(plan.pk, finished.pk)),
            "Verify action",
            "Record verification",
        ),
        (
            reverse("nonconformance:capa-action-extend", args=(plan.pk, open_action.pk)),
            "Ask for more time",
            "Ask for more time",
        ),
        (
            reverse(
                "nonconformance:capa-extension-decide", args=(waiting.action.capa_id, waiting.pk)
            ),
            "Decide on more time",
            "Record decision",
        ),
    ]
    sign_in(page, "demo_supervisor", demo.password)
    problems = []
    for url, heading, submit in forms:
        page.goto(url)
        dialog = dialog_of(page)
        expect(dialog.get_by_role("heading", level=1)).to_contain_text(heading)
        expect(dialog.get_by_role("button", name=submit, exact=True)).to_be_visible()
        check_surface(page, view, f"{heading} as a direct dialog", problems)

    page.route("**/js/form-dialog.js", lambda route: route.abort())
    for url, heading, submit in forms:
        page.goto(url)
        expect(page.locator("#vr-form-dialog")).to_be_hidden()
        main = page.get_by_role("main")
        expect(main.get_by_role("heading", level=1)).to_contain_text(heading)
        expect(main.get_by_role("button", name=submit, exact=True)).to_be_visible()
        check_surface(page, view, f"{heading} as a standalone page", problems)
    assert not problems, "\n".join(problems)


# Round 2


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("reader", ["assignee", "owner", "supervisor", "owner-and-assignee"])
def test_round2_plan_controls_before_and_after_asking_for_time(page, demo, plan, reader, size):
    from accounts.models import User
    from nonconformance import capa_services

    usernames = {
        "assignee": "demo_technical",
        "owner": "demo_client_services",
        "supervisor": "demo_supervisor",
        "owner-and-assignee": "demo_technical",
    }
    username = usernames[reader]
    if reader == "owner-and-assignee":
        plan = capa_services.set_owner(
            actor=User.objects.get(username="demo_supervisor"),
            capa=plan,
            expected_revision=plan.revision,
            owner=User.objects.get(username=username),
            reason="Assigned both the action and the CAPA.",
        )

    page.set_viewport_size(size)
    sign_in(page, username, demo.password)
    open_plan(page, plan)
    row = plan_row(page, FIRST)
    expected = ["Mark done", "Ask for more time"]
    change_url = None
    if reader == "supervisor":
        expected.append("Open change record")
        action = plan.actions.get(description=FIRST)
        change_url = reverse("documents:changes:from-action", args=(plan.pk, action.pk))
    has_menu = reader != "assignee"
    if has_menu:
        expected.extend(["Change action", "Remove action"])

    def check_row(labels):
        menu = row.get_by_role("button", name=re.compile("^Actions"))
        if has_menu:
            expect(menu).to_be_visible()
            menu.click()
        else:
            expect(menu).to_have_count(0)
        expect(row.get_by_role("link")).to_have_text(labels)
        for label in labels:
            expect(row.get_by_role("link", name=label, exact=True)).to_be_visible()
        if change_url:
            link = row.get_by_role("link", name="Open change record", exact=True)
            expect(link).to_have_attribute("href", change_url)
        if has_menu:
            menu.click()

    check_row(expected)
    use(row, "Ask for more time")
    dialog = dialog_of(page)
    field(dialog, "New due date").fill(iso(40))
    field(dialog, "Reason").fill("The revised timetable arrives next week.")
    dialog.get_by_role("button", name="Ask for more time", exact=True).click()
    expect(extension_row(page, FIRST)).to_contain_text("Waiting for a decision")
    check_row([name for name in expected if name != "Ask for more time"])
    use(row, "Mark done")
    expect(dialog_of(page).get_by_role("heading", name="Mark done", exact=True)).to_be_visible()


def test_round2_assignee_can_follow_both_plain_links_on_a_phone_without_script(
    browser, live_server, demo, plan
):
    with browser.new_context(
        base_url=live_server.url, java_script_enabled=False, viewport={"width": 390, "height": 844}
    ) as context:
        page = context.new_page()
        sign_in(page, "demo_technical", demo.password)
        for label in ("Mark done", "Ask for more time"):
            open_plan(page, plan)
            row = plan_row(page, FIRST)
            expect(row.get_by_role("button", name=re.compile("^Actions"))).to_have_count(0)
            link = row.get_by_role("link", name=label, exact=True)
            expect(link).to_be_visible()
            link.scroll_into_view_if_needed()
            box = link.bounding_box()
            assert box["width"] >= 44 and box["height"] >= 44
            assert box["x"] >= 0 and box["x"] + box["width"] <= 391
            link.click()
            expect(page.get_by_role("heading", level=1)).to_have_text(label)
            expect(page.get_by_role("button", name=label, exact=True)).to_be_visible()
