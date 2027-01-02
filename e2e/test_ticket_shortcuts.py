"""Keyboard triage acts only on opt-in and opens the same tickets as the number links."""

from contextlib import contextmanager

import pytest
from conftest import View
from helpers import field
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def toggle(page, name):
    page.get_by_role("button", name="Display", exact=True).click()
    with page.expect_response("**/preferences/") as saved:
        page.get_by_role("button", name=name, exact=True).click()
    assert saved.value.status == 204


def test_keyboard_triage(page: Page, view: View, sign_in_as):
    from core.models import AccessKind, AccessRecord

    sign_in_as("client_services")
    page.goto("/requests/?view=all&status=open&sort=clock")
    links = page.locator("#ticket-list .vr-row-link")
    boxes = page.locator('input[name="requests"]')
    selected = page.locator(".vr-bulk-trigger" if view.phone else ".vr-bulkbar")
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    before = reads.count()
    expect(page.locator(".vr-ticket-group").first).to_be_visible()
    assert page.locator("#ticket-list .vr-table-wrap").evaluate(
        "el => el.scrollWidth <= el.clientWidth"
    )
    expect(selected).to_be_hidden()
    page.keyboard.press("j")
    page.keyboard.press("x")
    expect(page.locator(".vr-ticket-highlight")).to_have_count(0)
    expect(boxes.first).not_to_be_checked()

    lookup = page.locator("#vr-lookup-q")
    page.keyboard.press("/")
    expect(lookup).not_to_be_focused()
    toggle(page, "Keyboard shortcuts")
    page.reload()
    if not view.phone:
        page.keyboard.press("/")
        expect(lookup).to_be_focused()
        lookup.press("/")
        expect(lookup).to_have_value("/")
    page.get_by_role("button", name="Help", exact=True).click()
    page.keyboard.press("j")
    expect(page.locator(".vr-ticket-highlight")).to_have_count(0)
    page.get_by_role("button", name="Close documentation").click()
    for key in ("Shift+j", "Control+j", "Alt+j", "Meta+j"):
        page.keyboard.press(key)
    expect(page.locator(".vr-ticket-highlight")).to_have_count(0)
    page.keyboard.press("j")
    expect(links.first).to_be_focused()
    page.keyboard.press("j")
    expect(links.nth(1)).to_be_focused()
    page.keyboard.press("k")
    expect(links.first).to_be_focused()
    page.keyboard.press("x")
    expect(boxes.first).to_be_checked()
    expect(selected).to_be_visible()
    page.keyboard.press("x")
    expect(selected).to_be_hidden()
    assert reads.count() == before

    if view.phone:
        page.get_by_role("button", name="Filter and sort").click()
    search = page.locator('#ticket-list input[name="q"]')
    search.press_sequentially("jkoxrnl")
    expect(search).to_have_value("jkoxrnl")
    if view.phone:
        page.keyboard.press("Escape")
        expect(page.get_by_role("dialog")).to_have_count(0)
    expect(boxes.first).not_to_be_checked()
    assert reads.count() == before

    links.first.focus()
    page.keyboard.press("n")
    composer = page.locator("#composer")
    message = field(composer, "Message")
    expect(message).to_be_focused()
    expect(composer.get_by_label("Note", exact=True)).to_be_checked()
    assert reads.count() == before + 1
    message.press_sequentially("jknrolx")
    expect(message).to_have_value("jknrolx")
    expect(composer.get_by_label("Note", exact=True)).to_be_checked()
    page.locator("#main").focus()
    page.keyboard.press("r")
    expect(message).to_be_focused()
    expect(composer.get_by_label("Note", exact=True)).to_be_checked()
    message.fill("")
    for key, mode in [("r", "Reply"), ("l", "Log contact")]:
        page.locator("#main").focus()
        page.keyboard.press(key)
        expect(message).to_be_focused()
        expect(composer.get_by_label(mode, exact=True)).to_be_checked()
    page.goto("/requests/?view=all&status=open")
    toggle(page, "Keyboard shortcuts")
    page.keyboard.press("j")
    expect(page.locator(".vr-ticket-highlight")).to_have_count(0)
    assert not page.console_errors


def test_hovering_over_menu_pauses_ticket_shortcuts(page: Page, sign_in_as):
    from core.models import AccessKind, AccessRecord

    sign_in_as("client_services")
    page.goto("/requests/?view=all&status=open")
    toggle(page, "Split view")
    toggle(page, "Keyboard shortcuts")
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    before = reads.count()
    number = page.locator("#ticket-list .vr-row-link").first
    page.keyboard.press("j")
    expect(number).to_be_focused()

    trigger = page.locator("button.vr-menu-opener")
    menu = page.locator("#vr-nav")
    trigger.hover()
    expect(menu).to_be_visible()
    page.keyboard.press("x")
    page.keyboard.press("o")
    page.keyboard.press("/")
    expect(number).to_be_focused()
    expect(page.locator('input[name="requests"]:checked')).to_have_count(0)
    assert "ticket=" not in page.url
    assert reads.count() == before

    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    page.keyboard.press("o")
    heading = page.locator("#ticket-content .vr-page-title")
    expect(heading).to_be_focused()
    page.mouse.move(0, 0)
    trigger.hover()
    expect(menu).to_be_visible()
    page.keyboard.press("r")
    expect(heading).to_be_focused()
    page.keyboard.press("Escape")
    page.keyboard.press("n")
    composer = page.locator("#ticket-content #composer")
    expect(field(composer, "Message")).to_be_focused()
    expect(composer.get_by_label("Note", exact=True)).to_be_checked()
    assert reads.count() == before + 1
    assert not page.console_errors


@pytest.mark.parametrize("search", ["Find", "Search"])
def test_escape_clears_search_before_closing_ticket(page: Page, sign_in_as, search):
    from core.models import AccessKind, AccessRecord

    sign_in_as("client_services")
    page.goto("/requests/?view=all&status=open")
    toggle(page, "Split view")
    toggle(page, "Keyboard shortcuts")
    number = page.locator("#ticket-list .vr-row-link").first
    number.press("Enter")
    expect(page.locator("#ticket-content .vr-page-title")).to_be_focused()
    address = page.url
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    before = reads.count()
    if search == "Find":
        page.keyboard.press("/")
        query = page.locator("#vr-lookup-q")
    else:
        page.locator("#ticket-list .vr-filter-button").click()
        query = page.locator('#ticket-list input[name="q"]')
    query.fill("Example")
    page.keyboard.down("Escape")
    page.keyboard.down("Escape")  # Holding the key is still one press.
    page.keyboard.up("Escape")
    # If focus went to the ticket number, J and O would open another ticket.
    page.keyboard.type("job")
    expect(query).to_have_value("job")
    expect(query).to_be_focused()
    assert page.url == address
    assert reads.count() == before

    page.keyboard.press("Escape")
    expect(query).to_have_value("")
    page.keyboard.press("Escape")
    expect(number).to_be_focused()
    assert "ticket=" not in page.url
    assert not page.console_errors


def test_find_keeps_typing_when_phone_turns_portrait(page: Page, sign_in_as):
    from core.models import AccessKind, AccessRecord

    sign_in_as("client_services")
    page.goto("/requests/?view=all")
    toggle(page, "Keyboard shortcuts")
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    before = reads.count()
    page.set_viewport_size({"width": 844, "height": 390})
    page.keyboard.press("/")
    lookup = page.locator("#vr-lookup-q")
    expect(lookup).to_be_focused()
    page.keyboard.type("Example ")

    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.locator(".vr-thumbbar")).to_be_visible()
    # Outside Find, j and o would highlight and open a ticket.
    page.keyboard.type("job")
    expect(lookup).to_have_value("Example job")
    expect(lookup).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(page.locator(".vr-ticket-highlight")).to_have_count(0)
    assert reads.count() == before
    # At double text size the clear button must leave room to read the query.
    page.set_viewport_size({"width": 360, "height": 844})
    page.evaluate("document.documentElement.style.fontSize = '200%'")
    expect(lookup).to_be_focused()
    assert lookup.evaluate("""field => {
        const style = getComputedStyle(field);
        const padding = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
        return field.clientWidth - padding >= 2 * parseFloat(style.fontSize);
    }""")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.keyboard.press("Tab")
    clear = page.locator(".vr-lookup").get_by_role("button", name="Clear text")
    expect(clear).to_be_focused()
    expect(clear.locator("svg")).to_be_visible()
    page.keyboard.press("Tab")
    expect(lookup).to_be_hidden()
    expect(page.get_by_role("link", name="Find", exact=True)).to_be_visible()
    page.evaluate("document.documentElement.style.fontSize = ''")
    page.set_viewport_size({"width": 844, "height": 390})
    lookup.focus()
    page.set_viewport_size({"width": 390, "height": 844})
    expect(lookup).to_be_focused()
    display = page.get_by_role("button", name="Display", exact=True)
    display.click()
    expect(display).to_have_attribute("aria-expanded", "true")
    assert not page.console_errors


def test_ticket_search_keeps_typing_when_phone_turns_portrait(page: Page, sign_in_as):
    from core.models import AccessKind, AccessRecord

    page.set_viewport_size({"width": 844, "height": 390})
    sign_in_as("client_services")
    page.goto("/requests/?view=all")
    toggle(page, "Keyboard shortcuts")
    search = page.locator('#ticket-list input[name="q"]')
    search.fill("Example ")
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    before = reads.count()

    page.set_viewport_size({"width": 390, "height": 844})
    filters = page.get_by_role("button", name="Filter and sort", exact=True)
    expect(filters).to_be_visible()
    # Outside Search, J highlights the first ticket and O opens it.
    page.keyboard.type("job")
    expect(search).to_have_value("Example job")
    expect(search).to_be_focused()
    expect(filters).to_have_attribute("aria-expanded", "true")
    expect(page.locator(".vr-ticket-highlight")).to_have_count(0)
    assert reads.count() == before
    page.keyboard.press("Escape")
    expect(filters).to_be_focused()
    expect(filters).to_have_attribute("aria-expanded", "false")

    # Even a momentary loss of focus clears a search within a list of choices.
    page.set_viewport_size({"width": 844, "height": 390})
    page.get_by_role("button", name="More filters").click()
    page.get_by_role("combobox", name="Organization", exact=True).click()
    options = page.get_by_role("textbox", name="Filter options")
    options.fill("Exam")
    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.locator("#ticket-list .vr-grid-sheet.show")).to_be_visible()
    expect(options).to_be_focused()
    expect(options).to_be_in_viewport()
    page.keyboard.type("ple")
    expect(options).to_have_value("Example")
    assert reads.count() == before
    assert not page.console_errors


@pytest.mark.parametrize(("search", "width"), [("Find", 1024), ("Search", 390), ("Menu", 390)])
def test_search_keeps_focus_when_open_ticket_no_longer_fits(page: Page, sign_in_as, search, width):
    from core.models import AccessKind, AccessRecord

    sign_in_as("client_services")
    page.goto("/requests/?view=all&status=open")
    toggle(page, "Split view")
    toggle(page, "Keyboard shortcuts")
    queue = page.url
    number = page.locator("#ticket-list .vr-row-link").first
    number.press("Enter")
    expect(page.locator("#ticket-content .vr-page-title")).to_be_focused()
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    before = reads.count()
    if search == "Find":
        page.keyboard.press("/")
        query = page.locator("#vr-lookup-q")
    elif search == "Menu":
        page.keyboard.press("Control+k")
        query = page.locator("#vr-menu-search")
        expect(query).to_be_focused()
    else:
        page.locator("#ticket-list .vr-filter-button").click()
        query = page.locator('#ticket-list input[name="q"]')
    query.fill("Example ")

    page.set_viewport_size({"width": width, "height": 850})
    expect(page.locator("#ticket-workspace.is-split")).to_have_count(0)
    # On the full ticket page, R would start a reply.
    page.keyboard.type("ref")
    expect(query).to_have_value("Example ref")
    expect(query).to_be_focused()
    expect(query).to_be_in_viewport()
    assert page.url == queue
    expect(number).not_to_have_attribute("aria-current", "true")
    assert reads.count() == before
    assert not page.console_errors


@pytest.mark.parametrize("split", [False, True], ids=["rotation", "split"])
def test_bulk_transfer_keeps_typing_when_queue_narrows(page: Page, sign_in_as, split):
    from core.models import AccessKind, AccessRecord
    from locations.models import Region

    sign_in_as("supervisor")
    Region.objects.create(name="North")
    page.goto("/requests/?view=all&status=open")
    queue = page.url
    toggle(page, "Keyboard shortcuts")
    if split:
        toggle(page, "Split view")
        page.locator("#ticket-list .vr-row-link").first.press("Enter")
        expect(page.locator("#ticket-content .vr-page-title")).to_be_focused()
    else:
        page.set_viewport_size({"width": 844, "height": 390})
    selection = page.locator('input[name="requests"]').first
    selection.check()
    reason = page.get_by_role("textbox", name="Transfer reason")
    reason.fill("Use ")
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    before = reads.count()

    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.get_by_role("dialog", name="Change selected tickets")).to_be_visible()
    # Outside the field, R could start a reply or X could change the selection.
    page.keyboard.type("room six")
    expect(reason).to_have_value("Use room six")
    expect(reason).to_be_focused()
    expect(reason).to_be_in_viewport()
    expect(selection).to_be_checked()
    assert page.url == queue
    assert reads.count() == before
    page.keyboard.press("Escape")
    expect(page.locator(".vr-bulk-trigger")).to_be_focused()
    assert not page.console_errors


@pytest.mark.parametrize("width", [390, 1024])
@pytest.mark.parametrize("select_all", [False, True], ids=["row", "page"])
def test_narrowing_keeps_focus_on_ticket_selection(page: Page, sign_in_as, select_all, width):
    from core.models import AccessKind, AccessRecord

    sign_in_as("client_services")
    page.goto("/requests/?view=all&status=open")
    queue = page.url
    toggle(page, "Split view")
    page.locator("#ticket-list .vr-row-link").first.press("Enter")
    expect(page.locator("#ticket-content .vr-page-title")).to_be_focused()
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    before = reads.count()
    rows = page.locator('input[name="requests"]')
    selection = (
        page.get_by_role("checkbox", name="Select all tickets on this page")
        if select_all
        else rows.nth(4)
    )
    selection.press("Space")
    expect(selection).to_be_checked()

    page.set_viewport_size({"width": width, "height": 850})
    expect(page.locator("#ticket-workspace.is-split")).to_have_count(0)
    expect(selection).to_be_focused()
    expect(selection).to_be_in_viewport()
    expect(rows.nth(4)).to_be_checked()
    # Keep selecting as the window crosses the phone and Split view breakpoints
    # again, this time with no ticket open.
    for next_width in (1024 if width == 390 else 390, 1280, 1024):
        page.set_viewport_size({"width": next_width, "height": 850})
        expect(selection).to_be_focused()
        expect(selection).to_be_in_viewport()
        expect(selection).to_be_checked()
    assert page.url == queue
    assert reads.count() == before
    page.keyboard.press("Space")
    expect(page.locator('input[name="requests"]:checked')).to_have_count(0)
    assert not page.console_errors


def test_rotated_bulk_error_returns_to_selection_when_none_remain(page: Page, sign_in_as):
    from locations.models import Region

    sign_in_as("supervisor")
    Region.objects.create(name="North")
    page.set_viewport_size({"width": 844, "height": 390})
    page.goto("/requests/?view=all&status=open")
    selection = page.locator('input[name="requests"]').first
    selection.check()
    page.get_by_role("button", name="Apply to selected").click()
    expect(page.get_by_text("Choose a team or a person.")).to_be_visible()
    selection.uncheck()
    reason = page.get_by_role("textbox", name="Transfer reason")
    reason.fill("Use room six")
    sheet = page.get_by_role("dialog", name="Change selected tickets")
    page.set_viewport_size({"width": 390, "height": 844})
    expect(sheet).to_be_visible()
    page.set_viewport_size({"width": 844, "height": 390})
    expect(sheet).to_be_hidden()
    expect(reason).to_be_focused()
    page.set_viewport_size({"width": 390, "height": 844})
    expect(sheet).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("checkbox", name="Select all tickets on this page")).to_be_focused()
    assert not page.console_errors


@pytest.mark.parametrize("width", [390, 1024], ids=["phone", "tablet"])
def test_advanced_search_keeps_typing_when_split_view_returns(page: Page, sign_in_as, width):
    from core.models import AccessKind, AccessRecord

    sign_in_as("client_services")
    page.goto("/requests/")
    toggle(page, "Split view")
    toggle(page, "Keyboard shortcuts")
    page.set_viewport_size({"width": width, "height": 850})
    page.goto("/requests/?view=all#ticket-filters")
    search = page.locator('#ticket-list input[name="q"]')
    expect(search).to_be_focused()
    search.fill("Example ")
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    before = reads.count()

    page.set_viewport_size({"width": 1280, "height": 850})
    expect(page.locator("#ticket-workspace.is-split")).to_be_visible()
    expect(page.locator("#ticket-list .vr-grid-sheet.show")).to_have_count(0)
    # With shortcuts on, j and o would highlight and open a ticket outside the field.
    page.keyboard.type("job")
    expect(search).to_have_value("Example job")
    expect(search).to_be_focused()
    filters = page.locator("#ticket-list .vr-filter-button")
    expect(filters).to_have_attribute("aria-expanded", "true")
    expect(page.locator(".vr-ticket-highlight")).to_have_count(0)
    assert reads.count() == before

    filters.press("Enter")
    expect(filters).to_have_attribute("aria-expanded", "false")
    expect(search).to_be_hidden()
    assert not page.console_errors


def delay_ticket(page, sign_in_as, shortcut):
    sign_in_as("client_services")
    page.goto("/requests/?view=all&status=open")
    toggle(page, "Split view")
    toggle(page, "Keyboard shortcuts")
    delayed = []
    page.route("**/requests/*/?list=*", lambda route: delayed.append(route), times=1)
    page.keyboard.press("j")
    page.keyboard.press(shortcut)
    loading = page.locator("#ticket-pane [data-vr-loading]")
    expect(loading).to_be_visible()
    return delayed, loading


@contextmanager
def pending_ticket(page, sign_in_as, shortcut, unavailable):
    delayed, loading = delay_ticket(page, sign_in_as, shortcut)
    yield

    if unavailable:
        delayed[0].fulfill(status=503, body="Unavailable")
        expect(page.locator("#ticket-read-error")).to_be_visible()
    else:
        delayed[0].continue_()
        expect(page.locator("#ticket-content .vr-page-title")).to_be_visible()
    expect(loading).to_be_hidden()
    assert "#" not in page.get_by_role("link", name="Full page").get_attribute("href")


@pytest.mark.parametrize("panel", ["Help", "Display"])
@pytest.mark.parametrize("unavailable", [False, True])
def test_pending_reply_keeps_focus_in_open_panel(page: Page, sign_in_as, panel, unavailable):
    opener = page.get_by_role("button", name=panel, exact=True)
    with pending_ticket(page, sign_in_as, "r", unavailable):
        opener.press("Enter")
        if panel == "Help":
            target = page.locator("#vr-documentation h2")
        else:
            page.keyboard.press("ArrowDown")
            target = page.get_by_role("button", name="Split view")
        expect(target).to_be_focused()

    expect(target).to_be_focused()
    expect(page.locator("#composer textarea[name=body]")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(opener).to_be_focused()
    expect(target).to_be_hidden()
    expect(page.get_by_role("link", name="Full page")).to_be_visible()


def test_switch_to_full_page_keeps_pending_note_from_display_menu(page: Page, sign_in_as):
    delayed, _ = delay_ticket(page, sign_in_as, "n")
    page.get_by_role("button", name="Display", exact=True).press("Enter")
    expect(page.get_by_role("button", name="Keyboard shortcuts")).to_be_visible()
    page.set_viewport_size({"width": 1024, "height": 850})
    expect(page.locator("#ticket-workspace")).to_have_count(0)
    delayed[0].abort()
    composer = page.locator("#composer")
    expect(composer.get_by_label("Note", exact=True)).to_be_checked()
    expect(field(composer, "Message")).to_be_focused()


def test_narrowing_cancels_pending_reply_when_typing_in_help(page: Page, sign_in_as):
    from core.models import AccessKind, AccessRecord

    delayed, _ = delay_ticket(page, sign_in_as, "r")
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    before = reads.count()
    page.get_by_role("button", name="Help", exact=True).press("Enter")
    search = page.get_by_role("searchbox", name="Find a field or action")
    search.fill("Key")
    page.set_viewport_size({"width": 1024, "height": 850})
    expect(page.locator("#ticket-workspace.is-split")).to_have_count(0)
    delayed[0].abort()
    page.keyboard.type("board")
    expect(search).to_have_value("Keyboard")
    expect(search).to_be_focused()
    expect(page.locator("#composer")).to_have_count(0)
    assert reads.count() == before


@pytest.mark.parametrize(
    ("width", "first", "second", "kind"),
    [
        (390, "r", "n", "Note"),
        (1024, "r", "l", "Log contact"),
        (None, "n", None, "Note"),
        (None, "r", "l", "Log contact"),
    ],
)
def test_entry_shortcut_survives_switch_to_full_page_while_ticket_opens(
    page: Page, sign_in_as, width, first, second, kind
):
    from core.models import AccessKind, AccessRecord

    delayed, _ = delay_ticket(page, sign_in_as, first)
    full_page = page.get_by_role("link", name="Full page")
    address = full_page.get_attribute("href").partition("#")[0]
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    before = reads.count()
    if second:
        page.keyboard.press(second)
    if width is None:
        full_page.press("Enter")
    else:
        page.set_viewport_size({"width": width, "height": 850})
    expect(page.locator("#ticket-workspace")).to_have_count(0)
    delayed[0].abort()

    composer = page.locator("#composer")
    expect(composer.get_by_label(kind, exact=True)).to_be_checked()
    expect(field(composer, "Message")).to_be_focused()
    expect(page).to_have_url(address)
    assert reads.count() == before + 1
    assert not page.console_errors


@pytest.mark.parametrize(
    ("first", "second", "kind"),
    [("r", "n", "Note"), ("o", "l", "Log contact"), ("o", "r", "Reply")],
)
def test_entry_shortcut_while_ticket_opens(page: Page, sign_in_as, first, second, kind):
    from core.models import AccessKind, AccessRecord

    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    with pending_ticket(page, sign_in_as, first, unavailable=False):
        before = reads.count()
        page.keyboard.press(second)

    composer = page.locator("#ticket-content #composer")
    expect(composer.get_by_label(kind, exact=True)).to_be_checked()
    expect(field(composer, "Message")).to_be_focused()
    assert reads.count() == before + 1
    assert not page.console_errors


@pytest.mark.parametrize(
    ("shortcut", "unavailable"), [("o", False), ("r", False), ("o", True), ("n", True)]
)
def test_pending_ticket_leaves_typing_in_find(page: Page, sign_in_as, shortcut, unavailable):
    lookup = page.locator("#vr-lookup-q")
    with pending_ticket(page, sign_in_as, shortcut, unavailable):
        page.keyboard.press("/")
        expect(lookup).to_be_focused()
        page.keyboard.type("Example ")
    # Outside Find, R could start a reply and the rest would go into its message.
    page.keyboard.type("ref")
    expect(lookup).to_have_value("Example ref")
    expect(lookup).to_be_focused()
    expect(page.locator("#composer textarea[name=body]")).to_be_hidden()
    if not unavailable:
        assert not page.console_errors


@pytest.mark.parametrize(("shortcut", "unavailable"), [("o", False), ("r", False), ("o", True)])
def test_pending_ticket_keeps_the_new_highlight(page: Page, sign_in_as, shortcut, unavailable):
    from core.models import AccessKind, AccessRecord

    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    links = page.locator("#ticket-list .vr-row-link")
    with pending_ticket(page, sign_in_as, shortcut, unavailable):
        before = reads.count()
        page.keyboard.press("j")
        expect(links.nth(1)).to_be_focused()

    page.keyboard.press("x")
    boxes = page.locator('input[name="requests"]')
    expect(boxes.nth(1)).to_be_checked()
    expect(boxes.first).not_to_be_checked()
    expect(links.nth(1)).to_be_focused()
    expect(page.locator("#composer textarea[name=body]")).to_be_hidden()
    assert reads.count() == before + (0 if unavailable else 1)
    if not unavailable:
        assert not page.console_errors


@pytest.mark.parametrize("width", [1024, 390])
def test_narrowing_keeps_the_next_ticket_highlighted(page: Page, sign_in_as, width):
    from core.models import AccessKind, AccessRecord

    sign_in_as("client_services")
    page.goto("/requests/?view=all&status=open")
    toggle(page, "Split view")
    toggle(page, "Keyboard shortcuts")
    queue = page.url
    links = page.locator("#ticket-list .vr-row-link")
    links.first.press("Enter")
    expect(page.locator("#ticket-content .vr-page-title")).to_be_focused()
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    before = reads.count()
    # Stacked phone rows can push the highlighted number below the viewport.
    for _ in range(4):
        page.keyboard.press("j")
    target = links.nth(4)
    expect(target).to_be_focused()
    number = target.inner_text()

    page.set_viewport_size({"width": width, "height": 850})
    expect(page.locator("#ticket-workspace.is-split")).to_have_count(0)
    expect(target).to_be_focused()
    expect(target).to_be_in_viewport()
    assert page.url == queue
    assert reads.count() == before

    page.keyboard.press("r")
    expect(page.locator("h1")).to_contain_text(number)
    expect(field(page.locator("#composer"), "Message")).to_be_focused()
    assert reads.count() == before + 1
    assert not page.console_errors


def test_pane_shortcuts_follow_focus_without_extra_reads(page: Page, sign_in_as):
    from core.models import AccessKind, AccessRecord

    sign_in_as("client_services")
    page.goto("/requests/?view=all&status=open")
    toggle(page, "Split view")
    toggle(page, "Keyboard shortcuts")
    reads = AccessRecord.objects.filter(kind=AccessKind.TICKET)
    before = reads.count()
    links = page.locator("#ticket-list .vr-row-link")
    page.keyboard.press("j")
    expect(links.first).to_be_focused()
    assert reads.count() == before
    page.keyboard.press("o")
    expect(page.locator("#ticket-content .vr-page-title")).to_be_focused()
    assert reads.count() == before + 1
    page.keyboard.press("j")
    expect(links.nth(1)).to_be_focused()
    assert reads.count() == before + 1
    page.keyboard.press("l")
    composer = page.locator("#ticket-content #composer")
    expect(field(composer, "Message")).to_be_focused()
    expect(composer.get_by_label("Log contact", exact=True)).to_be_checked()
    expect(links.nth(1)).to_have_attribute("aria-current", "true")
    assert reads.count() == before + 2
    page.locator("#ticket-pane").focus()
    page.keyboard.press("n")
    expect(composer.get_by_label("Note", exact=True)).to_be_checked()
    assert reads.count() == before + 2
    # A row highlighted before Back is not a new choice while the ticket loads.
    page.locator("#ticket-pane").focus()
    page.keyboard.press("j")
    expect(links.nth(2)).to_be_focused()
    page.go_back()
    expect(page.locator("#ticket-content .vr-page-title")).to_be_focused()
    expect(page.locator(".vr-ticket-highlight")).to_have_count(0)
    expect(links.first).to_have_attribute("aria-current", "true")
    assert reads.count() == before + 3

    # An explicit shortcut on the ticket being restored still belongs to that ticket.
    delayed = []
    page.route("**/requests/*/?list=*", lambda route: delayed.append(route), times=1)
    page.go_forward()
    expect(page.locator("#ticket-pane [data-vr-loading]")).to_be_visible()
    page.keyboard.press("k")
    page.keyboard.press("j")
    expect(links.nth(1)).to_be_focused()
    page.keyboard.press("n")
    delayed[0].continue_()
    expect(field(composer, "Message")).to_be_focused()
    expect(composer.get_by_label("Note", exact=True)).to_be_checked()
    assert reads.count() == before + 4
    assert not page.console_errors


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_bulk_form_without_script(page: Page, sign_in_as):
    sign_in_as("client_services")
    page.goto("/requests/?view=all")
    choice = page.locator('tbody input[name="requests"]').first
    apply = page.get_by_role("button", name="Apply to selected")
    for width in (1280, 360):
        page.set_viewport_size({"width": width, "height": 800})
        expect(page.get_by_role("link", name="Find", exact=True)).to_be_visible()
        expect(apply).to_be_hidden()
        choice.check()
        expect(apply).to_be_visible()
        choice.uncheck()
    choice.check()
    apply.click()
    expect(page.get_by_text("Choose a team or a person.")).to_be_visible()
    expect(choice).to_be_checked()


@pytest.mark.browser_context_args(has_touch=True, viewport={"width": 820, "height": 1180})
def test_tablet_shows_names_in_full_and_honours_chosen_columns(page: Page, sign_in_as):
    from accounts.models import User
    from core.models import UserPreference

    sign_in_as("client_services")
    page.goto("/requests/?view=all")
    expect(page.locator('[data-vr-col="updated_at"]')).to_have_count(0)
    expect(page.locator('[data-vr-col="assignee"]')).to_have_count(0)
    UserPreference.objects.create(
        user=User.objects.get(username="demo_client_services"),
        key="grid:desk.requests:v3",
        value={"order": [], "hidden": []},
    )
    page.reload()
    expect(page.locator('[data-vr-col="updated_at"]')).to_be_visible()
    expect(page.locator('[data-vr-col="assignee"]')).to_be_visible()
    assert page.locator("#ticket-list .vr-clip > span").evaluate_all(
        "cells => cells.length && cells.every(cell => cell.scrollWidth <= cell.clientWidth + 1)"
    )
