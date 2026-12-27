"""A seeded shift change with a flagged note and an attached dispatch record."""

import re

import pytest
from helpers import field
from playwright.sync_api import expect
from test_ticket_workspace import toggle

from desk.models import EntryKind, HandoverOutcome, ServiceRequest, ShiftHandover, ShiftHandoverEnd

pytestmark = pytest.mark.django_db(transaction=True)

FLAG = "Flag for shift handover"
ACKNOWLEDGE = "Acknowledge handover"
NEXT_STEP = "Check the synthetic dispatch log before calling the clinic."
SEEDED_STEP = "Call the clinic back after Interfaces verifies the report was delivered."


def seeded_ticket():
    return ServiceRequest.objects.get(subject="Result not received for order ORD-TEST-000042")


def queue_picker(page, *, phone, count):
    if phone:
        page.get_by_role("button", name="Views", exact=True).click()
        picker = page.locator(".vr-view-menu")
    else:
        picker = page.get_by_role("navigation", name="Queues", exact=True)
    item = picker.get_by_role("link", name=re.compile(rf"^Shift handovers\s+{count}$"))
    expect(item).to_be_visible()
    return item


def test_an_incoming_shift_acknowledges_each_note_from_the_queue(page, sign_in_as, view):
    sign_in_as("client_services")
    ticket = seeded_ticket()
    page.goto("/requests/")
    queue_picker(page, phone=view.phone, count=1).click()
    page.get_by_role("link", name=ticket.number, exact=True).click()
    pending_link = page.get_by_role("link", name="Read the latest pending handover")
    expect(pending_link).to_be_visible()
    if view.phone:
        for width in (360, 430):
            page.set_viewport_size({"width": width, "height": view.viewport["height"]})
            assert pending_link.bounding_box()["height"] >= 44
        page.set_viewport_size(view.viewport)
    expect(page.get_by_role("button", name=ACKNOWLEDGE)).to_have_count(0)

    page.get_by_role("link", name="Add entry", exact=True).click()
    editor = page.locator("#composer")
    note = editor.get_by_label("Note", exact=True)
    reply = editor.get_by_label("Reply", exact=True)
    flag = editor.get_by_role("checkbox", name=FLAG)
    reply.check()
    expect(flag).to_be_hidden()
    note.check()
    flag.check()
    assert page.evaluate("window.vrTicketDraft.hasDraft()")
    reply.check()
    expect(flag).to_be_hidden()
    note.check()
    expect(flag).to_be_checked()
    field(editor, "Message").fill(NEXT_STEP)
    assert page.evaluate("window.vrKeptTyping.collect()[0].values.handover") == "on"
    editor.locator("input[type=file]").set_input_files(
        {"name": "route.txt", "mimeType": "text/plain", "buffer": b"Synthetic route check."}
    )
    editor.get_by_role("button", name="Send").click()
    conversation = page.get_by_role("region", name="Conversation", exact=True)
    expect(conversation.get_by_text(NEXT_STEP, exact=True)).to_be_visible()
    flagged = ShiftHandover.objects.get(entry__request=ticket, entry__body=NEXT_STEP)
    assert flagged.entry.attachments.count() == 1
    expect(conversation.get_by_text("Handover pending", exact=True)).to_have_count(2)
    expect(conversation.get_by_role("button", name=ACKNOWLEDGE)).to_have_count(0)

    page.get_by_role("button", name="Help", exact=True).click()
    help_drawer = page.get_by_role("dialog", name="Page documentation")
    expect(help_drawer.get_by_text(FLAG, exact=True).first).to_be_visible()
    help_drawer.get_by_role("button", name="Close documentation").click()

    page.context.clear_cookies()
    sign_in_as("supervisor")
    page.goto("/requests/")
    queue_picker(page, phone=view.phone, count=1).click()
    if not view.phone:
        toggle(page)
    page.get_by_role("link", name=ticket.number, exact=True).click()

    recent_note = conversation.locator(".vr-entry-note").filter(has_text=NEXT_STEP)
    old_note = conversation.locator(".vr-entry-note").filter(has_text=SEEDED_STEP)
    expect(recent_note.get_by_role("button", name=ACKNOWLEDGE)).to_have_accessible_description(
        NEXT_STEP
    )
    recent_note.get_by_role("button", name=ACKNOWLEDGE).press("Enter")
    expect(recent_note).to_contain_text("Handover acknowledged by Demo Supervisor")
    expect(recent_note).to_contain_text("Demo Client services")
    expect(recent_note.locator("time")).to_have_count(2)
    if not view.phone:
        expect(recent_note).to_be_focused()
    old_note.get_by_role("button", name=ACKNOWLEDGE).click()
    expect(old_note).to_contain_text("Handover acknowledged by Demo Supervisor")
    assert (
        ShiftHandoverEnd.objects.filter(
            handover__entry__request=ticket, outcome=HandoverOutcome.ACKNOWLEDGED
        ).count()
        == 2
    )

    page.goto("/requests/?view=handovers")
    queue_picker(page, phone=view.phone, count=0)
    expect(page.get_by_role("link", name=ticket.number, exact=True)).to_have_count(0)
    if view.phone:
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    assert not page.console_errors


@pytest.mark.parametrize(
    "no_script",
    [
        pytest.param(False, id="with-script"),
        pytest.param(
            True,
            id="without-script",
            marks=pytest.mark.browser_context_args(java_script_enabled=False),
        ),
    ],
)
def test_switching_from_note_to_reply_sends_an_ordinary_reply(page, sign_in_as, no_script):
    sign_in_as("client_services")
    ticket = seeded_ticket()
    page.goto(f"/requests/{ticket.pk}/")
    editor = page.locator("#composer")
    editor.get_by_label("Note", exact=True).check()
    flag = editor.get_by_role("checkbox", name=FLAG)
    flag.check()
    editor.get_by_label("Reply", exact=True).check()
    expect(flag).to_be_hidden()
    body = "We will call the clinic with the next update."
    field(editor, "Message").fill(body)
    with page.expect_request(
        lambda request: request.method == "POST" and "/entries/" in request.url
    ) as posted:
        editor.get_by_role("button", name="Send").click()
    assert ('name="handover"' in posted.value.post_data) == no_script
    expect(page.get_by_text("Reply sent.", exact=True)).to_be_visible()
    entry = ticket.entries.get(body=body, kind=EntryKind.REPLY)
    assert not ShiftHandover.objects.filter(entry=entry).exists()
    assert not page.console_errors
