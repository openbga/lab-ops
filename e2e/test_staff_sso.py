"""Staff single sign-on through the entrance, account administration and sign-in history."""

import re
from itertools import product
from pathlib import Path
from secrets import token_urlsafe

import pytest
from conftest import ACTION_TIMEOUT_MS, NAVIGATION_TIMEOUT_MS
from django.contrib.auth.models import Group
from django.urls import reverse
from helpers import make_user, sign_in
from playwright.sync_api import Page, expect

from accounts import oidc
from accounts.models import User
from core.models import Lab

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.confirmation]

ISSUER = "https://staff-identity.example.invalid"
SUBJECT = "synthetic-echo-shift-339"
CODE = "synthetic-browser-code"
SSO = "Staff single sign-on"
REFUSAL = f"{SSO} did not finish. Try again or sign in with your local account."
VIEWS = [
    pytest.param(width, theme, id=f"{width}-{theme}")
    for width, theme in product((360, 430, 1280), ("light", "dark"))
]


def configure_provider(settings):
    settings.PUBLIC_URL = "https://lab.example.invalid"
    settings.STAFF_OIDC_ISSUER = ISSUER
    settings.STAFF_OIDC_CLIENT_ID = "lab-browser-test"
    settings.STAFF_OIDC_CLIENT_SECRET = token_urlsafe(18)
    settings.STAFF_OIDC_TRUST_SECOND_FACTOR = True


def install_local_provider(monkeypatch, live_server):
    # All browser navigation stays on the live test server. The real sign-in form,
    # redirect, callback, account match and subsequent session are exercised.
    def authorize(provider, *, state, nonce, verifier):
        assert provider.issuer == ISSUER
        assert state and nonce and verifier
        return live_server.url + reverse("staff_sso_callback", query={"state": state, "code": CODE})

    def identify(provider, *, code, nonce, verifier):
        assert provider.issuer == ISSUER and code == CODE
        assert nonce and verifier
        return SUBJECT

    monkeypatch.setattr(oidc, "authorize", authorize)
    monkeypatch.setattr(oidc, "identify", identify)


def appearance(page: Page, width: int, theme: str):
    page.set_viewport_size({"width": width, "height": 860})
    page.emulate_media(color_scheme=theme)


def check_layout(page: Page, request, theme: str, name: str):
    admin = page.locator("body.vr-documentation-admin").count() == 1
    if admin:
        expect(page.locator("html")).to_have_attribute(
            "data-theme", re.compile(f"^(auto|{theme})$")
        )
    else:
        expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)

    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), name
    directory = request.config.getoption("--screenshots-dir")
    if directory:
        width = page.viewport_size["width"]
        path = Path(directory) / f"{name}-{width}-{theme}.png"
        page.screenshot(path=path, full_page=True, animations="disabled")


def open_help(page: Page, title: str, task: str):
    button = page.get_by_role("button", name="Help", exact=True)
    button.press("Enter")
    drawer = page.get_by_role("dialog", name="Page documentation")
    expect(drawer.get_by_role("heading", name=title, exact=True)).to_be_focused()
    expect(drawer.get_by_role("heading", name=task, exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()
    expect(button).to_be_focused()


def keyboard_sign_in(page: Page):
    local = page.get_by_role("button", name="Sign in", exact=True)
    staff = page.get_by_role("button", name=SSO, exact=True)
    local.focus()
    for _ in range(4):
        page.keyboard.press("Tab")
        if staff.evaluate("button => button === document.activeElement"):
            break
    expect(staff).to_be_focused()
    if page.viewport_size["width"] < 576:
        assert staff.bounding_box()["height"] >= 44
    page.keyboard.press("Enter")


def new_page(new_context, width: int, theme: str):
    context = new_context()
    context.set_default_timeout(ACTION_TIMEOUT_MS)
    context.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
    page = context.new_page()
    appearance(page, width, theme)
    return page


@pytest.mark.parametrize(("width", "theme"), VIEWS)
def test_staff_sign_in_link_and_removal(
    page: Page, width, theme, settings, monkeypatch, live_server, new_context, request
):
    appearance(page, width, theme)
    install_local_provider(monkeypatch, live_server)
    Lab.objects.create(name="Example Reference Laboratory")
    password = token_urlsafe(18)
    owner = User.objects.create_superuser("e2e_link_owner", "link-owner@example.invalid", password)
    owner.groups.add(Group.objects.get_or_create(name="admin")[0])
    staff = make_user("e2e_echo_staff", password, "supervisor")
    account_url = reverse("admin:accounts_user_change", args=[staff.pk])
    login_url = reverse("account_login")
    history_url = reverse("account-sign-ins")

    settings.STAFF_OIDC_ISSUER = ""
    page.goto(login_url)
    expect(page.get_by_role("button", name=SSO, exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Sign in", exact=True)).to_be_visible()
    check_layout(page, request, theme, "staff-sign-in-disabled")

    sign_in(page, owner.username, password, visit=False)
    page.goto(account_url)
    expect(page.get_by_text("No provider configured.", exact=True)).to_be_visible()

    configure_provider(settings)
    page.reload()
    page.get_by_role("link", name=SSO, exact=True).press("Enter")
    expect(page.get_by_role("heading", name=SSO, exact=True, level=1)).to_be_visible()
    expect(page.get_by_text(ISSUER, exact=True)).to_be_visible()
    check_layout(page, request, theme, "staff-sign-in-link")
    open_help(page, SSO, "Link a staff account")

    page.get_by_label("Subject").fill(SUBJECT)
    page.get_by_label("Reason").fill(
        "Verified the provider account for the synthetic evening shift."
    )
    page.get_by_label("Your password").fill(password)
    page.get_by_role("button", name="Link account", exact=True).press("Enter")
    expect(page).to_have_url(re.compile(re.escape(account_url) + "$"))
    expect(page.get_by_text(re.compile(r"^Linked ·"))).to_be_visible()
    assert SUBJECT not in page.content()

    provider_session = new_page(new_context, width, theme)
    provider_session.goto(history_url)
    expect(provider_session).to_have_url(re.compile(re.escape(login_url) + r"\?next="))
    check_layout(provider_session, request, theme, "staff-sign-in-enabled")
    open_help(provider_session, "Sign in", "Use staff single sign-on")
    keyboard_sign_in(provider_session)
    expect(provider_session).to_have_url(re.compile(re.escape(history_url) + "$"))
    history = provider_session.get_by_role("table", name="Recent activity")
    entry = history.get_by_role("row").filter(has_text=f"{SSO} with trusted second factor")
    expect(entry).to_contain_text("Signed in")
    current_browser = entry.get_by_text("This browser", exact=True)
    assert current_browser.evaluate("""badge => {
        const text = document.createRange();
        text.selectNode(badge.lastChild);
        return text.getClientRects().length === 1;
    }""")
    assert SUBJECT not in provider_session.content()
    assert CODE not in provider_session.content()
    check_layout(provider_session, request, theme, "staff-sign-in-history")

    local_session = new_page(new_context, width, theme)
    sign_in(local_session, staff.username, password)
    local_session.goto(history_url)
    expect(local_session.get_by_role("heading", name="Sign-in history", level=1)).to_be_visible()

    # An administrator can remove an active link when the deployment disables sign-on.
    settings.STAFF_OIDC_ISSUER = ""
    page.get_by_role("link", name=SSO, exact=True).press("Enter")
    expect(page.get_by_text("This link cannot be used to sign in now.")).to_be_visible()
    expect(page.get_by_label("Subject")).to_have_count(0)
    assert SUBJECT not in page.content()
    check_layout(page, request, theme, "staff-sign-in-remove")
    open_help(page, SSO, "Remove a staff sign-in link")
    page.get_by_label("Reason").fill("The synthetic evening shift has ended.")
    confirm_password = page.get_by_label("Your password")
    if confirm_password.is_visible():
        confirm_password.fill(password)
    page.get_by_role("button", name="Remove link", exact=True).press("Enter")
    expect(page).to_have_url(re.compile(re.escape(account_url) + "$"))

    provider_session.goto(history_url)
    expect(provider_session).to_have_url(re.compile(re.escape(login_url) + r"\?next="))
    expect(provider_session.get_by_role("button", name=SSO, exact=True)).to_have_count(0)

    local_session.reload()
    expect(local_session).to_have_url(re.compile(re.escape(history_url) + "$"))
    ended = local_session.get_by_role("row").filter(has_text=f"{SSO} link removed")
    expect(ended).to_contain_text("Signed out")

    configure_provider(settings)
    provider_session.goto(login_url)
    keyboard_sign_in(provider_session)
    expect(provider_session.get_by_text(REFUSAL, exact=True)).to_be_visible()
    expect(provider_session.get_by_role("button", name="Sign in", exact=True)).to_be_visible()
    check_layout(provider_session, request, theme, "staff-sign-in-refused")
    assert not page.console_errors, page.console_errors
