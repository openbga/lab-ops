"""Filter the staff menu by the work a destination supports, without searching records."""

from pathlib import Path

import pytest
from conftest import DESKTOP, NARROW
from helpers import field, open_staff_menu, pick, sign_out, staff_menu_link
from playwright.sync_api import expect

from core.models import Lab, UserPreference

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_menu_hover_preserves_focus_and_click_keeps_it_open(page, sign_in_as, request, scheme):
    page.set_viewport_size(DESKTOP)
    page.emulate_media(color_scheme=scheme, reduced_motion="no-preference")
    sign_in_as("admin")
    trigger = page.locator("button.vr-menu-opener")
    menu = page.locator("#vr-nav")
    backdrop = page.locator(".offcanvas-backdrop")
    expect(menu.locator(".vr-menu-search:not([hidden])")).to_be_attached()
    search = menu.get_by_role("searchbox")
    find = page.locator("#vr-lookup-q")
    find.fill("example")
    trigger.hover()
    expect(menu).to_be_visible()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    expect(find).to_be_focused()
    expect(backdrop).to_be_visible()
    expect(backdrop).to_have_css("pointer-events", "none")
    expect(menu).not_to_have_attribute("aria-modal", "true")
    expect(menu.get_by_role("list", name="Queues")).to_be_visible()
    headings = menu.locator(".vr-menu-column .vr-nav-section:first-child .vr-nav-heading")
    boxes = [heading.bounding_box() for heading in headings.all()]
    assert len(boxes) == 4
    assert len({box["y"] for box in boxes}) == 1
    assert len({box["x"] for box in boxes}) == 4
    menu.get_by_role("link", name="New ticket").hover()
    expect(find).to_be_focused()
    page.mouse.move(0, 0)
    expect(menu).to_be_hidden()
    expect(backdrop).to_have_count(0)
    expect(trigger).to_have_attribute("aria-expanded", "false")
    expect(menu.locator("[data-vr-workspace]")).to_have_count(0)
    trigger.hover()
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    expect(backdrop).to_have_count(0)
    expect(find).to_be_focused()
    expect(find).to_have_value("example")
    find.clear()

    # The disappearing backdrop exposes Menu under a stationary pointer.
    trigger.click()
    expect(search).to_be_focused()
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()
    page.evaluate(
        "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
    )
    expect(menu).to_be_hidden()

    trigger.click()
    page.mouse.move(0, 0)
    expect(search).to_be_focused()
    expect(menu).to_have_css("transform", "none")
    for surface in (menu, backdrop):
        expect(surface).to_have_css("transition-duration", "0s")
    expect(menu.get_by_role("list", name="Queues")).to_be_visible()
    expect(menu.locator(".vr-menu-favorites a")).to_have_text(["Dashboard", "Tickets", "Clients"])
    if output := request.config.getoption("--screenshots-dir"):
        page.screenshot(path=Path(output) / f"staff-menu-{scheme}.png")
    favorites = menu.get_by_role("button", name="Favorites", exact=True)
    favorites.click()
    expect(menu.get_by_role("list", name="Favorites")).to_be_visible()
    expect(headings.first).to_be_hidden()
    menu.get_by_role("button", name="All sections").click()
    expect(headings.first).to_be_visible()

    page.set_viewport_size(NARROW)
    expect(menu.locator("[data-vr-choose-section]")).to_be_visible()
    expect(favorites).to_be_visible()
    if output:
        page.screenshot(path=Path(output) / f"staff-menu-phone-{scheme}.png")
    page.evaluate("document.documentElement.style.fontSize = '200%'")
    expect(menu.get_by_role("button", name="Close navigation")).to_be_in_viewport(ratio=1)
    assert menu.evaluate("el => el.scrollWidth <= el.clientWidth")
    favorites.click()
    expect(menu.get_by_role("list", name="Favorites")).to_be_visible()
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    assert not page.console_errors


def test_wide_menu_opens_under_its_button(page, sign_in_as, request):
    page.clock.install()
    page.set_viewport_size({"width": 2560, "height": 1100})
    sign_in_as("admin")
    trigger = page.locator("button.vr-menu-opener")
    menu = page.locator("#vr-nav")
    expect(menu.locator(".vr-menu-search:not([hidden])")).to_be_attached()
    trigger.hover()
    expect(menu).to_be_visible()
    button = trigger.bounding_box()
    panel = menu.bounding_box()
    assert panel["x"] == pytest.approx(button["x"], abs=1)
    if output := request.config.getoption("--screenshots-dir"):
        expect(menu.get_by_role("list", name="Queues")).to_be_visible()
        page.screenshot(path=Path(output) / "staff-menu-wide.png")

    # Even a pause in the top bar padding should let the pointer reach the menu.
    x = button["x"] + button["width"] / 2
    page.mouse.move(x, (button["y"] + button["height"] + panel["y"]) / 2)
    page.clock.fast_forward(1000)
    page.mouse.move(x, panel["y"] + 8)
    assert menu.evaluate("el => el.matches(':hover')")

    trigger.click()
    expect(menu.get_by_role("searchbox")).to_be_focused()
    assert menu.bounding_box()["x"] == pytest.approx(panel["x"], abs=1)
    page.set_viewport_size({"width": 1280, "height": 800})
    expect(menu).to_be_in_viewport(ratio=1)
    assert not page.console_errors


def test_hover_menu_controls_and_form_return_focus(page, sign_in_as):
    page.set_viewport_size(DESKTOP)
    sign_in_as("technical")
    trigger = page.locator("button.vr-menu-opener")
    menu = page.locator("#vr-nav")
    expect(menu.locator(".vr-menu-search:not([hidden])")).to_be_attached()
    trigger.hover()
    search = menu.get_by_role("searchbox")
    search.click()
    page.mouse.move(0, 0)
    expect(search).to_be_focused()
    search.fill("New ticket")
    page.keyboard.press("Escape")
    expect(search).to_have_value("")
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    expect(trigger).to_be_focused()

    # Clicking a star activates the dialog without changing or doubling the shade.
    trigger.hover()
    star = menu.get_by_role("button", name="Favorite · Due", exact=True)
    star.hover()
    backdrop = page.locator(".offcanvas-backdrop")
    shade = "el => [getComputedStyle(el).backgroundColor, getComputedStyle(el).opacity]"
    preview = backdrop.evaluate(shade)
    with page.expect_response("**/preferences/") as saved:
        star.click()
    assert saved.value.ok
    expect(star).to_be_focused()
    expect(backdrop).to_have_count(1)
    expect(backdrop).to_have_css("pointer-events", "auto")
    assert backdrop.evaluate(shade) == preview
    page.keyboard.press("Escape")
    expect(backdrop).to_have_count(0)

    trigger.hover()
    menu.get_by_role("link", name="New ticket").click()
    expect(page.locator("#vr-form-title")).to_have_text("New ticket")
    expect(menu).to_be_hidden()
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()
    assert not page.console_errors


@pytest.mark.parametrize("viewport", [DESKTOP, NARROW], ids=["desktop", "phone"])
def test_menu_search_by_purpose(page, sign_in_as, viewport):
    page.set_viewport_size(viewport)
    sign_in_as("admin")
    nav = page.locator("#vr-nav")
    expect(nav.locator(".vr-menu-search:not([hidden])")).to_be_attached()
    page.keyboard.press("Control+k")
    search = nav.get_by_role("searchbox", name="Search menu")
    expect(search).to_be_focused()
    trigger = page.locator('button[aria-controls="vr-nav"]:visible')
    expect(trigger).to_have_attribute("aria-expanded", "true")
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()
    expect(trigger).to_have_attribute("aria-expanded", "false")
    page.keyboard.press("Control+k")
    expect(search).to_be_focused()
    results = nav.locator("[data-vr-destination]").get_by_role("link")
    status = nav.locator(".vr-menu-result")
    expect(status).to_be_empty()
    original = results.count()
    assert original > 0
    assert nav.locator(".vr-nav-section a.vr-navlink").count() > 10

    # The purpose, summary, common tasks and names no other page uses come from its own guide.
    for query, name in [
        ("  SETUP   hours   OPENING ", "Business calendars"),
        ("audit seals", "Security settings"),
        ("second sign in factor", "Security settings"),
        ("first-response times", "Service targets"),
        ("metadata hosts", "Assistant access"),
    ]:
        search.fill(query)
        expect(results).to_have_count(1)
        expect(results).to_have_accessible_name(name)
        expect(nav.locator(".vr-menu-reason")).to_be_visible()
        expect(nav.locator("#vr-nav-clients")).to_be_hidden()
        expect(nav.locator("#vr-nav-setup")).to_be_visible()
        expect(status).to_contain_text("1")
    # A familiar name, or something set up beneath the destination, finds it by name.
    for query, name in [
        ("rule conditions", "Ticket rules"),
        ("SLA", "Service targets"),
        ("webhooks", "External systems"),
        ("passkeys", "Security settings"),
    ]:
        search.fill(query)
        expect(results).to_have_count(1)
        expect(results).to_have_accessible_name(name)
        expect(nav.locator(".vr-menu-reason")).to_have_count(0)
    search.fill("metadata hosts")
    pin = nav.get_by_role("button", name="Favorite · Assistant access")
    with page.expect_response("**/preferences/"):
        pin.click()
    expect(pin).to_have_attribute("aria-pressed", "true")
    expect(search).to_have_value("metadata hosts")
    search.press("ArrowDown")
    expect(results).to_be_focused()
    results.press("ArrowUp")
    expect(search).to_be_focused()

    search.fill("ticket")
    search.press("ArrowDown")
    first = nav.get_by_role("link").first
    expect(first).to_be_focused()
    first.press("Escape")
    search.fill("waiting on client")
    expect(nav.get_by_role("link", name="Waiting on client Tickets")).to_have_attribute(
        "href", "/requests/?view=waiting-client"
    )
    search.fill("quality capa")
    expect(results).to_have_count(2)
    expect(results.first).to_have_attribute("href", "/quality/capas/")
    search.press("Enter")
    expect(results.first).to_be_focused()
    results.first.press("Escape")
    expect(search).to_be_focused()
    expect(results).to_have_count(original)

    search.fill("no-such-destination")
    expect(status).to_contain_text("No matches")
    expect(results).to_have_count(0)
    expect(nav.locator(".vr-nav-heading:visible")).to_have_count(0)
    nav.get_by_role("button", name="Clear text").click()
    expect(search).to_be_focused()
    expect(results).to_have_count(original)
    expect(status).to_be_empty()
    search.fill("ticket category")
    expect(results).to_have_count(1)
    expect(results).to_have_accessible_name("Ticket categories")
    target = results.get_attribute("href")
    search.press("Enter")
    page.wait_for_url("**" + target)
    expect(page.get_by_role("heading", level=1, name="Ticket categories")).to_be_visible()
    assert not page.console_errors


def test_menu_search_respects_access_and_keeps_the_rail_preference(page, sign_in_as):
    page.set_viewport_size(DESKTOP)
    sign_in_as("technical")
    nav = open_staff_menu(page)
    search = nav.get_by_role("searchbox", name="Search menu")
    with page.expect_response("**/preferences/"):
        nav.get_by_role("button", name="Collapse menu").click()
    page.keyboard.press("Escape")
    expect(nav).to_be_hidden()
    page.keyboard.press("Meta+k")
    expect(search).to_be_focused()
    for query in ("opening hours", "security settings", "audit seals", "setup ticket"):
        search.fill(query)
        expect(nav.get_by_role("link")).to_have_count(0)
    search.press("Escape")
    expect(search).to_have_value("")
    search.press("Escape")
    expect(search).to_be_hidden()
    open_staff_menu(page)
    expect(nav.get_by_role("button", name="Expand menu")).to_be_visible()
    page.keyboard.press("Escape")
    expect(nav).to_be_hidden()
    assert (
        UserPreference.objects.get(user__username="demo_technical", key="nav.collapsed").value
        is True
    )
    lookup = page.locator("#vr-lookup-q")
    lookup.fill("keep typing")
    lookup.press("Control+k")
    expect(lookup).to_be_focused()
    expect(lookup).to_have_value("keep typing")
    assert not page.console_errors


@pytest.mark.parametrize("viewport", [DESKTOP, NARROW], ids=["desktop", "phone"])
def test_quick_access_uses_authorized_destinations(page, sign_in_as, viewport):
    page.set_viewport_size(viewport)
    sign_in_as("admin")
    link = staff_menu_link(page, "Security settings")
    menu = page.locator("#vr-nav")
    expect(menu.get_by_text("Access and data", exact=True)).to_be_visible()
    pin = menu.get_by_role("button", name="Favorite · Security settings", exact=True)
    with page.expect_response("**/preferences/") as saved:
        pin.click()
    assert saved.value.ok
    expect(pin).to_have_attribute("aria-pressed", "true")
    with page.expect_response("**/preferences/") as saved:
        link.click()
    assert saved.value.ok
    expect(page.get_by_role("heading", level=1)).to_have_text("Security settings")

    open_staff_menu(page)
    menu.get_by_role("button", name="Favorites", exact=True).click()
    pinned = menu.locator('[data-vr-menu-shortcuts="nav.pins"]')
    recent = menu.locator('[data-vr-menu-shortcuts="nav.recent"]')
    initial = ["Dashboard", "Tickets", "Client organizations"]
    expect(pinned.get_by_role("link")).to_have_text([*initial, "Security settings"])
    expect(recent.get_by_role("link")).to_have_count(0)
    with page.expect_response("**/preferences/"):
        pinned.get_by_role("button", name="Favorite · Security settings").click()
    expect(pinned.get_by_role("link")).to_have_text(initial)
    expect(recent.get_by_role("link")).to_have_text("Security settings")
    expect(recent.get_by_role("button")).to_be_focused()
    search = menu.get_by_role("searchbox")
    search.fill("audit seals")
    expect(menu.get_by_role("link")).to_have_count(1)
    expect(menu.get_by_role("link")).to_have_text("Security settings")
    assert not page.console_errors


def test_stale_preferences_cannot_restore_restricted_pages(page, sign_in_as):
    from accounts.models import User

    sign_in_as("technical")
    user = User.objects.get(username="demo_technical")
    for key in ("nav.pins", "nav.recent"):
        UserPreference.objects.update_or_create(
            user=user, key=key, defaults={"value": ["security-settings", "accounts-roles"]}
        )
    page.reload()
    menu = open_staff_menu(page)
    menu.locator('[data-vr-section="quick"]').click()
    expect(menu.locator("[data-vr-menu-shortcuts] a")).to_have_count(0)
    expect(menu.get_by_role("link", name="Security settings", include_hidden=True)).to_have_count(0)
    expect(menu.get_by_role("link", name="Accounts & roles", include_hidden=True)).to_have_count(0)
    expect(page.locator(".vr-favorites")).to_be_hidden()
    expect(menu.get_by_text("No favorites yet.")).to_be_visible()
    expect(menu.get_by_text("No recent pages yet.")).to_be_visible()
    assert not page.console_errors


def test_refused_pin_is_reported_inside_the_menu(page, sign_in_as):
    sign_in_as("technical")
    page.route("**/preferences/", lambda route: route.fulfill(status=400))
    menu = open_staff_menu(page)
    pin = menu.get_by_role("button", name="Favorite · Dashboard")
    pin.press("Space")
    expect(menu.get_by_role("alert")).to_contain_text("applies to this page only")
    expect(pin).to_be_focused()
    expect(page.locator("main [data-vr-request-error]")).to_have_count(0)


@pytest.mark.parametrize("viewport", [DESKTOP, NARROW], ids=["desktop", "phone"])
def test_late_favorite_error_does_not_interrupt_typing(page, sign_in_as, viewport):
    page.set_viewport_size(viewport)
    sign_in_as("technical")
    page.goto("/requests/find/")
    menu = open_staff_menu(page)
    held = []
    page.route("**/preferences/", lambda route: held.append(route), times=1)
    with page.expect_request("**/preferences/") as saving:
        menu.get_by_role("button", name="Favorite · Tickets", exact=True).press("Space")
    assert saving.value.post_data_json["key"] == "nav.pins"
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    search = page.locator("#find-q")
    search.fill("Example")
    held[0].fulfill(status=400)
    notice = page.locator("main [data-vr-request-error]")
    expect(notice).to_be_visible()
    expect(notice).to_contain_text("applies to this page only")
    expect(search).to_be_focused()
    page.keyboard.type(" Clinic")
    expect(search).to_have_value("Example Clinic")


@pytest.mark.parametrize("viewport", [DESKTOP, NARROW], ids=["desktop", "phone"])
def test_workspace_shortcuts_only_load_in_the_open_menu(page, sign_in_as, viewport):
    page.set_viewport_size(viewport)
    visits = []
    page.on(
        "request",
        lambda request: (
            visits.append(request) if request.url.endswith("/requests/menu-workspace/") else None
        ),
    )
    sign_in_as("admin")
    assert visits == []
    menu = open_staff_menu(page)
    queues = menu.get_by_role("list", name="Queues")
    expect(queues.get_by_role("link")).to_have_count(5)
    assert len(visits) == 1
    expect(queues.get_by_role("link").last).to_have_attribute("href", "/requests/?view=all")
    search = menu.get_by_role("searchbox")
    search.fill("no-such-destination")
    expect(menu.get_by_role("link")).to_have_count(0)
    search.press("Escape")
    expect(queues).to_be_visible()
    assert len(visits) == 1
    search.press("Escape")
    expect(menu).to_be_hidden()
    expect(menu.locator("[data-vr-workspace]")).to_have_count(0)
    page.route("**/requests/menu-workspace/", lambda route: route.fulfill(status=403))
    open_staff_menu(page)
    expect(menu.get_by_role("alert")).to_contain_text("Ticket shortcuts could not load")
    expect(queues).to_have_count(0)
    expect(menu.locator(".vr-nav-section").get_by_role("link", name="Dashboard")).to_be_visible()
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    page.unroute("**/requests/menu-workspace/")
    open_staff_menu(page)
    queues.get_by_role("link").last.click()
    page.wait_for_url("**/requests/?view=all")
    expect(page.get_by_role("heading", level=1)).to_have_text("All tickets")


@pytest.mark.parametrize("viewport", [DESKTOP, NARROW], ids=["desktop", "phone"])
def test_ticket_actions_leave_only_one_dialog_and_focus_the_right_control(
    page, sign_in_as, viewport
):
    page.set_viewport_size(viewport)
    sign_in_as("admin")
    menu = open_staff_menu(page)
    menu.get_by_role("button", name="Favorites", exact=True).click()
    menu.get_by_role("link", name="New ticket").click()
    expect(page.locator("#vr-form-title")).to_have_text("New ticket")
    expect(menu).to_be_hidden()
    expect(page.locator('[aria-modal="true"]')).to_have_count(1)
    page.keyboard.press("Escape")
    expect(page.locator('button[aria-controls="vr-nav"]:visible')).to_be_focused()

    # Both the link from another page and the fragment on the current All tickets list.
    for section in ("desk", "quick"):
        menu = open_staff_menu(page)
        if viewport == NARROW and section != "quick":
            menu.locator("[data-vr-choose-section]").click()
        menu.locator(f'[data-vr-section="{section}"]').click()
        menu.get_by_role("link", name="Advanced search").click()
        expect(menu).to_be_hidden()
        more = page.locator("#ticket-list .vr-grid-more")
        expect(more).to_be_visible()
        expect(page.locator("#ticket-list .vr-grid-search input")).to_be_focused()
        assert page.url.endswith("/requests/?view=all")
        if viewport == NARROW:
            page.keyboard.press("Escape")
            expect(page.locator("#ticket-list .vr-grid-sheet")).to_be_hidden()
        else:
            page.get_by_role("button", name="More filters").click()
            expect(more).to_be_hidden()
    assert not page.console_errors


def test_menu_keeps_keyboard_focus_between_bars(page, sign_in_as):
    page.set_viewport_size(DESKTOP)
    sign_in_as("technical")
    page.locator(".vr-favorites").get_by_role("link", name="Dashboard").focus()
    trigger = page.locator('button[aria-controls="vr-nav"]:visible')
    # A gradual resize hides Favorites before moving Menu to the bottom bar.
    for width in (844, 390, 1280):
        page.set_viewport_size({"width": width, "height": 800})
        expect(trigger).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.locator("#vr-nav.show:focus-within")).to_be_visible()
        page.keyboard.press("Escape")
        expect(trigger).to_be_focused()
    brand = page.locator(".vr-topbar .vr-brand")
    brand.focus()
    page.set_viewport_size(NARROW)
    expect(brand).to_be_focused()
    assert not page.console_errors


def test_menu_returns_focus_to_the_visible_trigger_after_rotation(page, sign_in_as):
    page.set_viewport_size(NARROW)
    sign_in_as("technical")
    for width in (844, 390):
        menu = open_staff_menu(page)
        page.set_viewport_size({"width": width, "height": 700})
        page.keyboard.press("Escape")
        expect(menu).to_be_hidden()
        expect(page.locator('button[aria-controls="vr-nav"]:visible')).to_be_focused()

    menu = open_staff_menu(page)
    picker = menu.locator("[data-vr-choose-section]")
    picker.focus()
    page.set_viewport_size(DESKTOP)
    expect(menu.locator("#vr-menu-search")).to_be_focused()
    menu.locator('[data-vr-section="desk"]').focus()
    page.set_viewport_size(NARROW)
    expect(picker).to_be_focused()
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    assert not page.console_errors


@pytest.mark.parametrize("start,end", [(390, 844), (844, 390)])
def test_menu_form_returns_focus_after_rotation(page, sign_in_as, start, end):
    page.set_viewport_size({"width": start, "height": end})
    sign_in_as("technical")
    trigger = page.locator('button[aria-controls="vr-nav"]:visible')
    trigger.press("Enter")
    menu = page.locator("#vr-nav")
    expect(page.locator("#vr-nav.show:focus-within")).to_be_visible()
    menu.get_by_role("searchbox").fill("New ticket")
    menu.get_by_role("link", name="New ticket", exact=True).press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog.get_by_role("heading", name="New ticket")).to_be_visible()
    page.set_viewport_size({"width": end, "height": start})
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    assert not page.console_errors


def test_unsaved_recent_visit_leaves_focus_in_find(page, sign_in_as):
    sign_in_as("technical")
    held = []
    page.route("**/preferences/", lambda route: held.append(route))
    with page.expect_request("**/preferences/") as saving:
        page.locator(".vr-topbar").get_by_role("link", name="Tickets", exact=True).click()
    lookup = page.locator("#vr-lookup-q")
    lookup.fill("unfinished")
    assert saving.value.post_data_json["key"] == "nav.recent"
    with page.expect_response("**/preferences/"):
        held[0].fulfill(status=400, body="Too many saved preferences.")
    page.wait_for_load_state("networkidle")
    expect(lookup).to_be_focused()
    expect(lookup).to_have_value("unfinished")
    expect(page.locator("[data-vr-request-error]")).to_have_count(0)


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_menu_without_script_keeps_the_page_in_view_until_requested(page, sign_in_as):
    sign_in_as("admin")
    menu = page.locator("#vr-nav")
    opener = page.get_by_role("link", name="Menu", exact=True)
    for viewport in (DESKTOP, NARROW):
        page.set_viewport_size(viewport)
        expect(menu).to_be_hidden()
        expect(page.locator("main h1")).to_be_in_viewport()
        opener.press("Enter")
        expect(menu).to_be_visible()
        expect(menu.get_by_role("link", name="Security settings")).to_be_visible()
        expect(menu.get_by_role("link", name="New ticket")).to_be_visible()
        expect(menu.get_by_role("link", name="Advanced search")).to_have_count(0)
        menu.get_by_role("link", name="Close navigation").click()
        expect(menu).to_be_hidden()
        expect(page.locator("main h1")).to_be_in_viewport()
    opener.click()
    menu.get_by_role("link", name="Security settings").click()
    expect(page.get_by_role("heading", level=1, name="Security settings")).to_be_in_viewport()
    expect(menu).to_be_hidden()


def test_star_changes_the_bar_and_an_empty_list_survives_until_reset(page, sign_in_as):
    page.set_viewport_size({"width": 1920, "height": 1080})
    sign_in_as("technical")
    bar = page.get_by_role("navigation", name="Favorites", exact=True)
    expected = ["Dashboard", "Tickets", "My tasks"]
    expect(bar.get_by_role("link")).to_have_text(expected)
    expect(bar.get_by_role("link", name="Dashboard")).to_have_attribute("aria-current", "page")
    menu = open_staff_menu(page)
    menu.locator('[data-vr-section="quick"]').click()
    quick = menu.get_by_role("list", name="Favorites")
    expect(menu.get_by_text("Using role defaults")).to_be_visible()
    for name in expected:
        button = quick.get_by_role("button", name=f"Favorite · {name}")
        expect(button).to_have_attribute("aria-pressed", "true")
        with page.expect_response("**/preferences/") as changed:
            button.press("Space")
        assert changed.value.ok
    expect(bar).to_be_hidden()
    page.reload()
    expect(page.locator(".vr-favorites")).to_be_hidden()
    menu = open_staff_menu(page)
    menu.locator('[data-vr-section="quick"]').click()
    expect(menu.get_by_text("No favorites yet.")).to_be_visible()
    Lab.objects.update(menu_defaults={"technical": ["due", "requests"]})
    page.reload()
    expect(page.locator(".vr-favorites")).to_be_hidden()
    menu = open_staff_menu(page)
    menu.locator('[data-vr-section="quick"]').click()
    with page.expect_response("**/preferences/") as restored:
        menu.get_by_role("button", name="Use role defaults").press("Enter")
    assert restored.value.ok
    expect(quick.get_by_role("link", name="Due")).to_be_focused()
    expect(bar.get_by_role("link")).to_have_text(["Due", "Tickets"])
    page.keyboard.press("Escape")
    page.reload()
    expect(bar.get_by_role("link")).to_have_text(["Due", "Tickets"])
    assert not UserPreference.objects.filter(
        user__username="demo_technical", key="nav.pins"
    ).exists()
    assert not page.console_errors


def test_more_favorites_preserves_order_and_keyboard_access_on_resize(page, sign_in_as):
    pages = [
        "dashboard",
        "requests",
        "clients",
        "due",
        "teams",
        "my-tasks",
        "to-decide",
        "training",
    ]
    Lab.objects.update(menu_defaults={"admin": pages})
    page.set_viewport_size({"width": 1200, "height": 800})
    sign_in_as("admin")
    bar = page.get_by_role("navigation", name="Favorites")
    more = bar.get_by_role("button", name="More favorites")
    expect(more).to_be_visible()
    more.press("Enter")
    extra = bar.locator(".dropdown-menu")
    expect(extra).to_be_visible()
    expected = [
        "Dashboard",
        "Tickets",
        "Clients",
        "Due",
        "Teams",
        "My tasks",
        "To decide",
        "Training",
    ]
    expect(bar.get_by_role("link")).to_have_text(expected)
    more.press("ArrowDown")
    expect(extra.get_by_role("link").first).to_be_focused()
    page.keyboard.press("Escape")
    expect(more).to_be_focused()
    more.click()
    extra.get_by_role("link", name="Training", exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Training")
    page.set_viewport_size({"width": 2560, "height": 1100})
    expect(more).to_be_hidden()
    expect(bar.get_by_role("link")).to_have_text(expected)
    expect(bar.get_by_role("link", name="Training")).to_have_attribute("aria-current", "page")
    # When a link no longer fits, hand keyboard focus to More, then to Menu.
    bar.get_by_role("link", name="Training", exact=True).focus()
    page.set_viewport_size({"width": 1200, "height": 800})
    expect(more).to_be_focused()
    more.press("ArrowDown")
    expect(extra.get_by_role("link").first).to_be_focused()
    page.set_viewport_size(NARROW)
    expect(bar).to_be_hidden()
    expect(page.locator('button[aria-controls="vr-nav"]:visible')).to_be_focused()
    expect(page.locator(".dropdown-menu.show")).to_have_count(0)
    menu = open_staff_menu(page)
    menu.get_by_role("button", name="Favorites", exact=True).click()
    expect(menu.get_by_role("list", name="Favorites").get_by_role("link")).to_have_count(len(pages))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not page.console_errors


@pytest.mark.parametrize("viewport", [DESKTOP, NARROW], ids=["desktop", "phone"])
def test_admin_edits_role_defaults_without_overwriting_personal_favorites(
    page, sign_in_as, viewport
):
    page.set_viewport_size(viewport)
    sign_in_as("admin")
    staff_menu_link(page, "Menu defaults").click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog.get_by_role("heading", name="Menu defaults")).to_be_visible()
    pick(field(dialog, "Technical staff"), ["teams", "due"])
    field(dialog, "Reason").fill("Keep team deadlines in reach.")
    dialog.get_by_role("button", name="Save defaults").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Menu defaults saved.")).to_be_visible()
    assert Lab.objects.get().menu_defaults == {
        "technical": ["dashboard", "requests", "my-tasks", "teams", "due"]
    }
    page.set_viewport_size({"width": 1920, "height": 1080})
    bar = page.get_by_role("navigation", name="Favorites", exact=True)
    expect(bar.get_by_role("link")).to_have_text(["Dashboard", "Tickets", "Clients"])
    sign_out(page)
    sign_in_as("technical")
    expect(bar.get_by_role("link")).to_have_text(
        ["Dashboard", "Tickets", "My tasks", "Teams", "Due"]
    )
    menu = open_staff_menu(page)
    search = menu.get_by_role("searchbox")
    search.fill("Teams")
    with page.expect_response("**/preferences/") as saved:
        menu.get_by_role("button", name="Favorite · Teams", exact=True).click()
    assert saved.value.ok
    search.fill("Clients")
    with page.expect_response("**/preferences/") as saved:
        menu.get_by_role("button", name="Favorite · Client organizations", exact=True).click()
    assert saved.value.ok
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    expect(bar.get_by_role("link")).to_have_text(
        ["Dashboard", "Tickets", "My tasks", "Due", "Clients"]
    )
    Lab.objects.update(menu_defaults={"technical": ["teams"]})
    page.reload()
    expect(bar.get_by_role("link")).to_have_text(
        ["Dashboard", "Tickets", "My tasks", "Due", "Clients"]
    )
    assert not page.console_errors


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_favorite_dialog_returns_focus_after_resize(page, sign_in_as, theme):
    pages = ["dashboard", "requests", "clients", "due", "teams", "my-tasks", "menu-defaults"]
    Lab.objects.update(menu_defaults={"admin": pages})
    wide = {"width": 1920, "height": 900}
    compact = {"width": 1200, "height": 800}
    page.emulate_media(color_scheme=theme)
    page.set_viewport_size(wide)
    sign_in_as("admin")
    bar = page.locator(".vr-favorites")
    favorite = bar.get_by_role("link", name="Menu defaults")
    more = bar.get_by_role("button", name="More favorites")
    menu = page.locator('button[aria-controls="vr-nav"]:visible')
    dialog = page.locator("#vr-form-dialog")
    for size, target in [(compact, more), (wide, favorite), (NARROW, menu)]:
        if more.is_visible():
            more.press("Enter")
        favorite.press("Enter")
        expect(dialog.get_by_role("heading", name="Menu defaults")).to_be_visible()
        page.set_viewport_size(size)
        expect(target).to_be_visible()
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(target).to_be_focused()
    assert not page.console_errors


def test_reset_waits_for_a_slow_star_save(page, sign_in_as):
    sign_in_as("technical")
    held = []
    page.route("**/preferences/", lambda route: held.append(route), times=1)
    menu = open_staff_menu(page)
    menu.locator('[data-vr-section="quick"]').click()
    with page.expect_request("**/preferences/") as first:
        menu.get_by_role("button", name="Favorite · Dashboard").click()
    assert first.value.post_data_json == {"key": "nav.pins", "value": ["requests", "my-tasks"]}
    reset = menu.get_by_role("button", name="Use role defaults")
    expect(reset).to_be_disabled()
    expect(menu.get_by_text("Saving favorites…")).to_be_visible()
    reset.press("Enter")
    star = menu.get_by_role("button", name="Favorite · Tickets")
    star.press("Space")
    expect(star).to_have_attribute("aria-pressed", "true")
    expect(reset).to_be_visible()
    with page.expect_response("**/preferences/"):
        held[0].continue_()
    expect(reset).to_be_enabled()
    with page.expect_request("**/preferences/") as saved:
        reset.press("Enter")
    assert saved.value.post_data_json == {"key": "nav.pins", "value": None}
    # Navigate immediately. The accepted reset was sent by this page.
    menu.get_by_role("list", name="Favorites").get_by_role("link", name="Tickets").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("My open")
    page.reload()
    expect(page.locator(".vr-favorites").get_by_role("link", name="Dashboard")).to_be_visible()
    assert not UserPreference.objects.filter(
        user__username="demo_technical", key="nav.pins"
    ).exists()
    assert not page.console_errors
