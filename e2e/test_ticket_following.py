"""Follow and mention colleagues on a staff ticket using the normal controls."""

import pytest
from django.urls import reverse
from helpers import field
from playwright.sync_api import expect
from test_kept_typing import staff_ticket
from test_phone_layout import PHONES

from accounts.models import User
from core.lookups import staff_label
from desk.follow_models import NoteMention, TicketFollow

pytestmark = pytest.mark.django_db(transaction=True)

MENTION = "Mention colleagues"
RECIPIENT = "demo_supervisor"


def select_colleague(page, editor):
    recipient = User.objects.get(username=RECIPIENT)
    label = staff_label(recipient)
    picker = editor.get_by_role("combobox", name=MENTION)
    picker.focus()
    picker.press_sequentially(RECIPIENT)
    expect(page.get_by_role("option", name=label, exact=True)).to_be_visible()
    picker.press("Enter")
    expect(editor.locator("[name=mentions] option:checked")).to_have_text(label)
    return recipient


def test_follow_and_mention_keyboard_journey(page, sign_in_as, view):
    ticket = staff_ticket()
    sign_in_as("client_services")
    page.goto(reverse("desk:request-detail", args=[ticket.pk]))
    follow = page.get_by_role("button", name="Follow ticket", exact=True)
    follow.press("Enter")
    unfollow = page.get_by_role("button", name="Unfollow ticket", exact=True)
    expect(unfollow).to_be_visible()
    assert TicketFollow.objects.get(ticket=ticket, user__username="demo_client_services").following
    unfollow.press("Enter")
    expect(follow).to_be_visible()

    editor = page.locator("#composer")
    note = editor.get_by_label("Note", exact=True)
    reply = editor.get_by_label("Reply", exact=True)
    picker = editor.get_by_role("combobox", name=MENTION)
    reply.check()
    expect(picker).to_be_hidden()
    note.press("Space")
    expect(picker).to_be_visible()
    recipient = select_colleague(page, editor)
    assert page.evaluate("window.vrTicketDraft.hasDraft()")
    reply.check()
    expect(picker).to_be_hidden()
    note.press("Space")
    expect(editor.locator("[name=mentions] option:checked")).to_have_text(staff_label(recipient))

    if view.phone:
        for size in PHONES:
            page.set_viewport_size(size)
            assert follow.bounding_box()["height"] >= 44
            assert (
                editor.locator(".vr-composer-mentions .ts-wrapper").bounding_box()["height"] >= 44
            )
            assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")

    message = field(editor, "Message")
    with page.expect_response(
        lambda response: response.request.method == "POST" and "/entries/" in response.url
    ) as refusal:
        editor.get_by_role("button", name="Send").press("Enter")
    assert refusal.value.status == 400
    expect(message).to_be_focused()
    expect(picker).to_be_visible()
    expect(editor.locator("[name=mentions] option:checked")).to_have_text(staff_label(recipient))

    body = "Please check the courier schedule."
    message.fill(body)
    editor.get_by_role("button", name="Send").press("Enter")
    expect(page.get_by_text("Note added.", exact=True)).to_be_visible()
    assert NoteMention.objects.get(entry__request=ticket, entry__body=body).user == recipient
    label = recipient.get_full_name() or recipient.get_username()
    expect(page.get_by_text(f"Mentioned {label}", exact=True)).to_be_visible()


def test_switching_to_reply_drops_the_mention_from_the_post(page, sign_in_as):
    ticket = staff_ticket()
    sign_in_as("client_services")
    page.goto(reverse("desk:request-detail", args=[ticket.pk]))
    editor = page.locator("#composer")
    editor.get_by_label("Note", exact=True).check()
    select_colleague(page, editor)
    editor.get_by_label("Reply", exact=True).check()
    expect(editor.get_by_role("combobox", name=MENTION)).to_be_hidden()
    field(editor, "Message").fill("The courier window is 15:00 to 16:00.")
    editor.get_by_role("button", name="Send").press("Enter")

    expect(page.locator(".vr-entry-body").first).to_contain_text("15:00 to 16:00")
    assert not NoteMention.objects.filter(entry__request=ticket).exists()
    assert not page.console_errors
