"""Read and work a queue in place. The list alone never opens a ticket."""

import pytest
from helpers import field, pick
from playwright.sync_api import expect

from accounts.models import User
from core.models import AccessKind, AccessRecord, UserPreference
from desk import services
from desk.models import EntryKind, ServiceRequest

pytestmark = pytest.mark.django_db(transaction=True)
QUEUE = "/requests/?view=all&sort=number"


def toggle(page):
    page.get_by_role("button", name="Display", exact=True).click()
    with page.expect_response("**/preferences/") as saved:
        page.get_by_role("button", name="Split view").click()
    assert saved.value.status == 204


def open_ticket():
    return ServiceRequest.objects.filter(status="open").order_by("pk").first()


def reads(ticket):
    return AccessRecord.objects.filter(kind=AccessKind.TICKET, ticket_id=ticket.pk).count()


def test_open_return_and_navigate(page, sign_in_as, view):
    sign_in_as("admin")
    if view.phone:
        UserPreference.objects.create(
            user=User.objects.get(username="demo_admin"), key="desk.split", value=True
        )
    page.goto(QUEUE)
    ticket = ServiceRequest.objects.order_by("pk").first()
    initial = reads(ticket)
    number = page.get_by_role("link", name=ticket.number, exact=True)
    pane = page.get_by_role("region", name="Ticket", exact=True)
    expect(pane).to_be_hidden()
    if view.phone:
        number.click()
        expect(page.locator("h1")).to_contain_text(ticket.number)
        expect(pane).to_be_hidden()
        assert reads(ticket) == initial + 1
        assert not page.console_errors
        return

    toggle(page)
    expect(pane).to_be_visible()
    assert reads(ticket) == initial
    number.press("Enter")
    heading = pane.locator(".vr-page-title")
    expect(heading).to_contain_text(ticket.number)
    expect(heading).to_be_focused()
    for width in (1200, 1280, 1440):
        page.set_viewport_size({"width": width, "height": 860})
        for region in (pane, page.get_by_role("region", name="Ticket list")):
            assert region.evaluate(
                """el => el.scrollHeight > el.clientHeight && el.scrollWidth <= el.clientWidth
                && Array.from(el.querySelectorAll('.vr-table-wrap'))
                    .every(wrap => wrap.scrollWidth <= wrap.clientWidth + 1)"""
            )
    assert reads(ticket) == initial + 1
    address = page.url
    assert address.endswith(QUEUE + f"&ticket={ticket.pk}")
    page.reload()
    expect(heading).to_be_focused()
    assert reads(ticket) == initial + 2
    following = ServiceRequest.objects.order_by("pk")[1]
    before_next = reads(following)
    pane.get_by_role("link", name="Next in list").click()
    expect(heading).to_contain_text(following.number)
    assert reads(following) == before_next + 1
    page.go_back()
    expect(heading).to_contain_text(ticket.number)
    assert reads(ticket) == initial + 3
    page.keyboard.press("Escape")
    expect(number).to_be_focused()
    assert page.url.endswith(QUEUE)
    page.goto(address)
    expect(heading).to_be_focused()
    pane.get_by_role("button", name="Close", exact=True).click()
    expect(number).to_be_focused()
    assert page.url.endswith(QUEUE)
    assert not page.console_errors


def test_narrowing_during_search_still_protects_a_draft(page, sign_in_as):
    sign_in_as("admin")
    page.goto(QUEUE)
    toggle(page)
    number = page.get_by_role("link", name=open_ticket().number, exact=True)
    number.click()
    pane = page.locator("#ticket-pane")
    pane.get_by_role("link", name="Add entry").click()
    message = field(pane, "Message")
    message.fill("Keep this draft.")
    page.locator("#vr-lookup-q").fill("Example")
    address = page.url
    page.once("dialog", lambda prompt: prompt.dismiss())
    with page.expect_event("dialog") as prompt:
        page.set_viewport_size({"width": 1024, "height": 850})
    assert prompt.value.type == "beforeunload"
    expect(message).to_have_value("Keep this draft.")
    assert page.url == address

    # An explicit close still returns to the ticket number at this width.
    page.once("dialog", lambda prompt: prompt.accept())
    pane.get_by_role("button", name="Close", exact=True).click()
    expect(number).to_be_focused()


@pytest.mark.parametrize("action", ["discard", "widen", "save"])
def test_narrowing_waits_for_ticket_form_to_close(page, sign_in_as, action):
    sign_in_as("admin")
    ticket = open_ticket()
    page.goto(QUEUE)
    toggle(page)
    queue = page.url
    page.get_by_role("link", name=ticket.number, exact=True).press("Enter")
    pane = page.locator("#ticket-pane")
    expect(pane.locator(".vr-page-title")).to_be_focused()
    before = reads(ticket)
    address = page.get_by_role("link", name="Full page").get_attribute("href")
    status = pane.get_by_role("link", name="Status", exact=True)
    status.press("Enter")
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Resolved").check()
    summary = field(dialog, "Resolution summary")
    summary.fill("Office ")
    prompts = []

    def dismiss(prompt):
        prompts.append(prompt.type)
        prompt.dismiss()

    page.on("dialog", dismiss)
    page.set_viewport_size({"width": 390, "height": 844})
    page.keyboard.type("confirmed.")
    expect(summary).to_have_value("Office confirmed.")
    expect(summary).to_be_focused()
    assert not prompts
    assert reads(ticket) == before

    if action == "widen":
        page.set_viewport_size({"width": 1280, "height": 850})
    if action == "save":
        dialog.get_by_role("button", name="Change status").press("Enter")
    else:
        page.keyboard.press("Escape")
        page.get_by_role("button", name="Discard changes").press("Enter")

    if action == "widen":
        expect(status).to_be_focused()
        assert reads(ticket) == before
    else:
        expect(page).to_have_url(address)
        expect(page.locator("h1")).to_contain_text(ticket.number)
        if action == "save":
            expect(page.locator(".vr-page-meta")).to_contain_text("Resolved")
            expect(page.get_by_text("Status changed.", exact=True)).to_be_visible()
        page.go_back()
        expect(page).to_have_url(queue)
        assert reads(ticket) == before + 1
    assert not page.console_errors


def test_work_in_the_pane(page, sign_in_as):
    sign_in_as("admin")
    ticket = open_ticket()
    page.goto(QUEUE)
    toggle(page)
    number = page.get_by_role("link", name=ticket.number, exact=True)
    before = reads(ticket)
    number.click()
    editor = page.locator("#composer")
    pane = page.locator("#ticket-pane")
    expect(editor).to_be_visible()
    expect(editor.locator("textarea[name=body]")).to_be_hidden()
    pane.get_by_role("link", name="Add entry").click()
    expect(field(editor, "Message")).to_be_focused()
    editor.get_by_label("Note", exact=True).check()
    field(editor, "Message").fill("Synthetic office contacted.")
    editor.locator("input[type=file]").set_input_files(
        {"name": "call.txt", "mimeType": "text/plain", "buffer": b"Synthetic office log."}
    )
    pick(field(editor, "Then set status"), label="Waiting on client")
    editor.get_by_role("button", name="Send").click()
    expect(page.get_by_text("Note added.", exact=True)).to_be_visible()
    expect(pane.locator(".vr-entry-body").first).to_contain_text("Synthetic office contacted.")
    expect(pane.locator("#conversation-heading")).to_be_focused()
    expect(number.locator("..")).to_contain_text("Waiting on client")
    assert reads(ticket) == before + 2
    with page.expect_download():
        pane.get_by_role("link", name="call.txt (download)").click()
    assert AccessRecord.objects.filter(kind=AccessKind.FILE, ticket_id=ticket.pk).count() == 1
    pane.get_by_role("link", name="Status", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Resolved").check()
    field(dialog, "Resolution summary").fill("Caller confirmed receipt.")
    dialog.get_by_role("button", name="Change status").click()
    expect(pane.locator(".vr-page-meta")).to_contain_text("Resolved")
    expect(number.locator("..")).to_contain_text("Resolved")
    assert reads(ticket) == before + 3
    assert not page.console_errors


def test_stale_pane_keeps_the_entry(page, sign_in_as):
    sign_in_as("admin")
    ticket = open_ticket()
    page.goto(QUEUE)
    toggle(page)
    page.get_by_role("link", name=ticket.number, exact=True).click()
    editor = page.locator("#composer")
    editor.locator(":scope > summary").click()
    editor.get_by_label("Note", exact=True).check()
    message = field(editor, "Message")
    message.fill("An unsent message.")
    revision = ticket.revision
    services.add_entry(
        actor=User.objects.get(username="demo_supervisor"),
        request=ticket,
        kind=EntryKind.NOTE,
        body="Another person's entry.",
        expected_revision=revision,
    )
    editor.get_by_role("button", name="Send").click()
    expect(editor.get_by_role("alert")).to_contain_text("This ticket changed")
    expect(editor.get_by_role("alert")).to_be_focused()
    expect(message).to_have_value("An unsent message.")
    expect(editor.locator('[name="expected_revision"]')).to_have_value(str(revision))
    expect(page.locator(".vr-entry-body").first).to_contain_text("Another person's entry.")
    assert not ticket.entries.filter(body="An unsent message.").exists()
    page.once("dialog", lambda prompt: prompt.dismiss())
    page.keyboard.press("Escape")
    expect(message).to_have_value("An unsent message.")


def test_dialog_uses_the_open_ticket_revision(page, sign_in_as):
    sign_in_as("admin")
    ticket = open_ticket()
    page.goto(QUEUE)
    toggle(page)
    page.get_by_role("link", name=ticket.number, exact=True).click()
    pane = page.locator("#ticket-pane")
    expect(pane.locator(".vr-page-title")).to_be_focused()
    revision = ticket.revision
    services.add_entry(
        actor=User.objects.get(username="demo_supervisor"),
        request=ticket,
        kind=EntryKind.NOTE,
        body="The office already confirmed.",
        expected_revision=revision,
    )
    dialog = page.get_by_role("dialog")
    pane.get_by_role("link", name="Add link").click()
    expect(dialog.locator('[name="expected_revision"]')).to_have_value(str(revision))
    dialog.get_by_role("button", name="Close form").click()
    expect(dialog).to_be_hidden()
    pane.get_by_role("link", name="Status", exact=True).click()
    expect(dialog.locator('[name="expected_revision"]')).to_have_value(str(revision))
    dialog.get_by_label("Resolved").check()
    field(dialog, "Resolution summary").fill("Entered before seeing another person's note.")
    dialog.get_by_role("button", name="Change status").click()
    expect(dialog.get_by_role("alert")).to_contain_text("This ticket changed")
    expect(field(dialog, "Resolution summary")).to_have_value(
        "Entered before seeing another person's note."
    )
    ticket.refresh_from_db()
    assert ticket.status == "open"


@pytest.mark.parametrize("failure", ["unavailable", "disconnected"])
def test_loading_and_failure_leave_other_numbers_available(page, sign_in_as, failure):
    sign_in_as("admin")
    page.goto(QUEUE)
    toggle(page)
    requests = []
    ticket, other = ServiceRequest.objects.order_by("pk")[:2]
    page.route(f"**/requests/{ticket.pk}/?*", lambda route: requests.append(route))
    page.get_by_role("link", name=ticket.number, exact=True).click()
    pane = page.locator("#ticket-pane")
    expect(pane.get_by_text("Loading ticket…")).to_be_visible()
    if failure == "disconnected":
        requests[0].abort("connectionreset")
    else:
        requests[0].fulfill(status=503, body="Unavailable")
    expect(pane.get_by_role("alert")).to_contain_text("Ticket unavailable")
    expect(pane.get_by_role("alert")).to_be_focused()
    expect(pane.get_by_text("Loading ticket…")).to_be_hidden()
    page.get_by_role("link", name=other.number, exact=True).click()
    expect(pane.locator(".vr-page-title")).to_contain_text(other.number)
    expect(pane.get_by_role("alert")).to_be_hidden()
    page.set_viewport_size({"width": 1199, "height": 840})
    expect(page.locator("h1")).to_contain_text(other.number)
    expect(pane).to_be_hidden()


@pytest.mark.parametrize("outcome", ["saved", "disconnected"])
def test_narrowing_waits_for_entry_save(page, sign_in_as, outcome):
    sign_in_as("admin")
    ticket = open_ticket()
    page.goto(QUEUE)
    toggle(page)
    queue = page.url
    page.get_by_role("link", name=ticket.number, exact=True).click()
    pane = page.locator("#ticket-pane")
    pane.get_by_role("link", name="Add entry").click()
    pane.get_by_label("Note", exact=True).check()
    message = field(pane, "Message")
    body = "Office confirmed the delivery time."
    message.fill(body)
    address = pane.get_by_role("link", name="Full page").get_attribute("href")
    prompts = []

    def dismiss(prompt):
        prompts.append(prompt.type)
        prompt.dismiss()

    page.on("dialog", dismiss)
    pending = []
    page.route(f"**/requests/{ticket.pk}/entries/**", lambda route: pending.append(route), times=1)
    pane.get_by_role("button", name="Send").click()
    expect(page.locator("#ticket-content")).to_have_attribute("inert", "")
    page.set_viewport_size({"width": 390, "height": 844})
    expect(pane.get_by_role("link", name="Full page")).to_be_in_viewport()
    assert not prompts

    if outcome == "saved":
        pending[0].continue_()
        expect(page).to_have_url(address)
        expect(page.get_by_text("Note added.", exact=True)).to_be_visible()
        expect(page.locator(".vr-entry-body").first).to_contain_text(body)
        page.go_back()
        expect(page).to_have_url(queue)
        assert not page.console_errors
    else:
        assert pending[0].fetch(max_redirects=0).status == 204
        pending[0].abort("connectionreset")
        warning = page.locator("#ticket-save-error")
        expect(warning).to_be_focused()
        expect(warning).to_be_in_viewport()
        expect(message).to_have_value(body)
        expect(message).to_be_editable()
        # The warning stays open while the queue switches between its two Select all boxes.
        page.set_viewport_size({"width": 1280, "height": 844})
        expect(page.locator("#ticket-workspace.is-split")).to_be_visible()
        selection = page.get_by_role("checkbox", name="Select all tickets on this page")
        selection.focus()
        page.set_viewport_size({"width": 1024, "height": 844})
        expect(page.locator("#ticket-workspace.is-split")).to_have_count(0)
        expect(selection).to_be_focused()
        expect(selection).to_be_in_viewport()
        expect(warning).to_be_visible()
        page.remove_listener("dialog", dismiss)
        page.once("dialog", lambda prompt: prompt.accept())
        pane.get_by_role("button", name="Close", exact=True).click()
        expect(pane).to_be_hidden()
        expect(page.get_by_role("link", name=ticket.number, exact=True)).to_be_focused()
        expect(page).to_have_url(queue)
    assert ticket.entries.filter(kind=EntryKind.NOTE, body=body).count() == 1


def test_lost_save_response_keeps_input_and_warns_to_check_ticket(page, sign_in_as):
    sign_in_as("admin")
    ticket = open_ticket()
    page.goto(QUEUE)
    toggle(page)
    # The ticket is still readable but no longer matches the queue.
    page.goto(QUEUE + f"&status=resolved&ticket={ticket.pk}")
    expect(page.get_by_role("link", name=ticket.number, exact=True)).to_have_count(0)
    editor = page.locator("#composer")
    editor.locator(":scope > summary").click()
    editor.get_by_label("Note", exact=True).check()
    message = field(editor, "Message")
    body = "Confirmed the delivery time."
    message.fill(body)

    # The change reached the server, but its confirmation never reached the browser.
    def lose_response(route):
        assert route.fetch(max_redirects=0).status == 204
        route.abort("connectionreset")

    page.route(f"**/requests/{ticket.pk}/entries/**", lose_response, times=1)
    editor.get_by_role("button", name="Send").click()
    warning = page.locator("#ticket-save-error")
    expect(warning).to_be_visible()
    expect(warning).to_be_focused()
    expect(page.locator("[data-vr-request-error]")).to_have_count(0)
    # Narrowing after the connection failed must also keep the warning and draft.
    page.once("dialog", lambda prompt: prompt.accept())
    page.set_viewport_size({"width": 390, "height": 844})
    expect(warning).to_be_in_viewport()
    expect(warning).to_be_focused()
    expect(message).to_have_value(body)
    expect(message).to_be_editable()
    assert ticket.entries.filter(kind=EntryKind.NOTE, body=body).count() == 1
    page.locator("#ticket-pane").get_by_role("button", name="Close", exact=True).click()
    expect(page.locator("#ticket-list")).to_be_focused()


def test_without_script_the_number_remains_a_link_to_the_page(page, sign_in_as):
    sign_in_as("admin")
    page.goto(QUEUE)
    toggle(page)
    ticket = open_ticket()
    context = page.context.browser.new_context(
        java_script_enabled=False, storage_state=page.context.storage_state()
    )
    try:
        plain = context.new_page()
        plain.goto(page.url)
        expect(plain.get_by_role("button", name="Display")).to_be_hidden()
        plain.get_by_role("link", name=ticket.number, exact=True).click()
        expect(plain.locator("h1")).to_contain_text(ticket.number)
        expect(plain.locator("form.vr-composer")).to_be_visible()
    finally:
        context.close()


def test_draft_returns_to_the_open_ticket_after_sign_in(page, demo):
    from datetime import timedelta

    from helpers import sign_in
    from test_kept_typing import STAFF, TYPED, idle, signed_in_at, staff_ticket

    ticket = staff_ticket()
    signed_in_at(page, demo, STAFF, QUEUE + f"&q={ticket.number}")
    toggle(page)
    page.get_by_role("link", name=ticket.number, exact=True).click()
    editor = page.locator("#composer")
    editor.locator(":scope > summary").click()
    editor.get_by_label("Note", exact=True).check()
    field(editor, "Message").fill(TYPED)
    editor.get_by_text("Time worked (optional, staff only)").press("Enter")
    field(editor, "Duration").fill("10")
    field(editor, "Work note").fill("Checked the ticket.")
    address = page.get_by_role("link", name="Full page").get_attribute("href")
    idle(page, STAFF, timedelta(seconds=3))
    expect(page.get_by_role("heading", name="Sign in", exact=True)).to_be_visible(timeout=15000)
    sign_in(page, STAFF, demo.password, visit=False)
    expect(page).to_have_url(address)
    expect(editor.locator("[data-vr-kept-notice]")).to_be_visible()
    expect(editor.get_by_label("Note", exact=True)).to_be_checked()
    expect(field(editor, "Message")).to_have_value(TYPED)
    expect(field(editor, "Duration")).to_be_visible()
    expect(field(editor, "Duration")).to_have_value("10")
    expect(field(editor, "Work note")).to_have_value("Checked the ticket.")
    assert not page.console_errors


def test_switch_while_loading_then_go_back_with_a_draft(page, sign_in_as):
    sign_in_as("admin")
    page.goto(QUEUE)
    toggle(page)
    first, second = ServiceRequest.objects.filter(status="open").order_by("pk")[:2]
    pane = page.locator("#ticket-pane")
    heading = pane.locator(".vr-page-title")
    delayed = []
    page.route(f"**/requests/{first.pk}/?*", lambda route: delayed.append(route), times=1)
    page.get_by_role("link", name=first.number, exact=True).click()
    expect(pane.get_by_text("Loading ticket…")).to_be_visible()
    page.get_by_role("link", name=second.number, exact=True).click()
    expect(heading).to_contain_text(second.number)
    delayed[0].abort()
    expect(pane.get_by_role("alert")).to_be_hidden()
    pane.get_by_role("link", name="Add entry").click()
    message = field(pane, "Message")
    message.fill("Keep this draft.")
    address = page.url
    page.once("dialog", lambda prompt: prompt.dismiss())
    page.go_back()
    expect(page).to_have_url(address)
    expect(message).to_have_value("Keep this draft.")
    page.once("dialog", lambda prompt: prompt.accept())
    page.go_back()
    expect(heading).to_contain_text(first.number)
    expect(heading).to_be_focused()
    expect(message).to_have_value("")
    # HTMX reports the intentionally cancelled read as a pair of console errors.
    assert page.console_errors in (
        [],
        ["htmx:afterRequest, [object HTMLDivElement]", "htmx:sendAbort, [object HTMLDivElement]"],
    )


def test_filter_after_opening_and_save_out_of_queue(page, sign_in_as):
    sign_in_as("admin")
    page.goto(QUEUE + "&status=open")
    toggle(page)
    ticket = open_ticket()
    number = page.get_by_role("link", name=ticket.number, exact=True)
    pane = page.locator("#ticket-pane")
    number.click()
    expect(pane.locator(".vr-page-title")).to_be_focused()
    page.get_by_role("button", name="Filter and sort").click()
    page.locator('#ticket-list input[name="q"]').fill(ticket.number)
    page.get_by_role("button", name="Apply", exact=True).click()
    expect(pane.get_by_text("Choose a ticket number to open it here.")).to_be_visible()
    assert "&ticket=" not in page.url and "q=" + ticket.number in page.url
    number.click()
    pane.get_by_role("link", name="Status", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Resolved").check()
    field(dialog, "Resolution summary").fill("Complete.")
    dialog.get_by_role("button", name="Change status").click()
    expect(pane.locator(".vr-page-meta")).to_contain_text("Resolved")
    expect(page.locator("#ticket-list")).to_contain_text("No tickets match")
    expect(number).to_have_count(0)
    pane.get_by_role("button", name="Close", exact=True).click()
    expect(page.locator("#ticket-list")).to_be_focused()
    assert not page.console_errors
