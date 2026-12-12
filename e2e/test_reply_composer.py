"""Use a template in the existing ticket draft, on its page or in the split view."""

import pytest
from helpers import field
from playwright.sync_api import expect
from test_kept_typing import staff_ticket
from test_phone_layout import PHONES, check
from test_ticket_workspace import QUEUE, open_ticket, toggle

from accounts.models import User
from desk.reply_templates import services

pytestmark = pytest.mark.django_db(transaction=True)


def template(kind, name, text, **kwargs):
    return services.create(
        actor=User.objects.get(username="demo_admin"), kind=kind, name=name, text=text, **kwargs
    )


def test_review_and_edit_before_sending(page, sign_in_as, view):
    ticket = staff_ticket()
    template(
        "reply", "Office <hours>", "Call our <office> about {ticket_number}.", team=ticket.team
    )
    template("note", "Staff reminder", "Call tomorrow.")
    if view.phone:
        template("reply", "A" * 120, "Check the address.")
    sign_in_as("client_services")
    page.goto(f"/requests/{ticket.pk}/")
    editor = page.locator("#composer")
    picker = editor.get_by_text("Insert template", exact=True)
    editor.get_by_label("Log contact").check()
    expect(picker).to_be_hidden()
    editor.get_by_label("Reply", exact=True).check()
    message = field(editor, "Message")
    message.fill("Thank you.")
    before = ticket.entries.count()
    picker.press("Enter")
    choose = editor.get_by_role("button", name=f"Office <hours> ({ticket.team.name})")
    expect(choose).to_be_visible()
    expect(editor.get_by_text("Staff reminder", exact=False)).to_have_count(0)
    if view.phone:
        problems = []
        for size in PHONES:
            page.set_viewport_size(size)
            check(page, "Open template choices", problems)
        assert not problems
    choose.press("Enter")
    expect(message).to_be_focused()
    draft = f"Thank you.\n\nCall our <office> about {ticket.number}."
    expect(message).to_have_value(draft)
    assert ticket.entries.count() == before
    assert page.evaluate("window.vrTicketDraft.hasDraft()")
    assert page.evaluate("window.vrKeptTyping.collect()[0].values.body") == draft
    message.press("End")
    message.press_sequentially(" Ask for Kim.")
    editor.get_by_role("button", name="Send").click()
    expect(page.locator(".vr-entry-body").first).to_contain_text("Ask for Kim.")
    sent = ticket.entries.get(kind="reply", body__endswith=" Ask for Kim.")
    assert sent.body.replace("\r\n", "\n") == draft + " Ask for Kim."
    assert not page.console_errors


def test_note_in_split_view_keeps_its_audience_files_and_text(page, sign_in_as):
    ticket = open_ticket()
    template("note", "Staff reminder", "Check the route.")
    sign_in_as("admin")
    page.goto(QUEUE)
    toggle(page)
    page.get_by_role("link", name=ticket.number, exact=True).click()
    editor = page.locator("#composer")
    editor.locator(":scope > summary").click()
    note = editor.get_by_label("Note", exact=True)
    note.check()
    picker = editor.get_by_text("Insert template", exact=True)
    picker.press("Enter")
    choice = editor.get_by_role("button", name="Staff reminder (All staff)")
    choice.press("Escape")
    expect(picker).to_be_focused()
    picker.press("Enter")
    choice.press("Enter")
    message = field(editor, "Message")
    expect(message).to_have_value("Check the route.")
    files = editor.locator("input[type=file]")
    files.set_input_files({"name": "route.txt", "mimeType": "text/plain", "buffer": b"Office"})
    page.once("dialog", lambda dialog: dialog.dismiss())
    editor.get_by_label("Reply", exact=True).click()
    expect(note).to_be_checked()
    expect(note).to_be_focused()
    expect(message).to_have_value("Check the route.")
    assert files.evaluate("input => input.files[0].name") == "route.txt"
    editor.get_by_role("button", name="Send").click()
    expect(page.get_by_text("Note added.", exact=True)).to_be_visible()
    assert ticket.entries.get(body="Check the route.").kind == "note"
    assert not page.console_errors


def test_changing_mode_while_waiting_drops_the_old_selection(page, sign_in_as):
    ticket = staff_ticket()
    template("note", "Private follow-up", "Contact the team.")
    sign_in_as("client_services")
    page.goto(f"/requests/{ticket.pk}/")
    editor = page.locator("#composer")
    editor.get_by_label("Note", exact=True).check()
    editor.get_by_text("Insert template", exact=True).click()
    pending = []
    page.route("**/templates/?*template=*", lambda route: pending.append(route))
    with page.expect_request("**/templates/?*template=*"):
        editor.get_by_role("button", name="Private follow-up (All staff)").click()
    editor.get_by_label("Reply", exact=True).check()
    message = field(editor, "Message")
    message.fill("Thank you.")
    pending[0].fulfill(json={"text": "Contact the team."})
    with page.expect_response("**/templates/?*"):
        editor.get_by_text("Insert template", exact=True).click()
    expect(message).to_have_value("Thank you.")
