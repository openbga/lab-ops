"""Personal keys on Chromium's disposable authenticator and the local Django test server."""

import re
from itertools import product
from pathlib import Path
from secrets import token_urlsafe

import pytest
from accessibility import Audit, page_routes
from conftest import View
from django.urls import reverse
from helpers import contrast_failures, field, make_user, sign_in, sign_out, theme_samples
from playwright.sync_api import Page, expect

from accounts.models import SignInFactor
from clients.models import Client
from core.models import Lab, SecondFactorRule

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.confirmation]

ACCOUNT = r"^(E2E |Account$)"
USE_KEY = "Use a passkey or security key"
VIEWS = list(product((360, 430, 1280), ("light", "dark")))
WEB_AUTHN_ROUTES = {
    "mfa_add_webauthn",
    "mfa_reauthenticate_webauthn",
    "mfa_list_webauthn",
    "mfa_edit_webauthn",
    "mfa_remove_webauthn",
}


@pytest.fixture
def virtual_key(page: Page):
    """The virtual authenticator and all its keys live only on this test tab."""
    session = page.context.new_cdp_session(page)
    session.send("WebAuthn.enable")
    try:
        session.send(
            "WebAuthn.addVirtualAuthenticator",
            {
                "options": {
                    "protocol": "ctap2",
                    "transport": "usb",
                    "hasResidentKey": True,
                    "hasUserVerification": True,
                    "isUserVerified": True,
                    "automaticPresenceSimulation": True,
                }
            },
        )
        yield
    finally:
        session.send("WebAuthn.disable")
        session.detach()


@pytest.fixture(params=VIEWS, ids=lambda view: f"{view[0]}-{view[1]}")
def key_view(page: Page, request, virtual_key):
    width, theme = request.param
    page.set_viewport_size({"width": width, "height": 860})
    page.emulate_media(color_scheme=theme)
    return View(page.viewport_size, theme)


@pytest.fixture
def check_page(page: Page, key_view, request):
    """Review the screen and its Help drawer. Only save pictures when requested."""
    width, theme = key_view.viewport["width"], key_view.theme
    directory = request.config.getoption("--screenshots-dir")

    def capture(name):
        expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name
        if directory:
            path = Path(directory) / f"keys-{name}-{width}-{theme}.png"
            page.screenshot(path=path, full_page=True, animations="disabled")

    def check(name, title):
        capture(name)
        assert not contrast_failures(theme_samples(page))
        help_button = page.get_by_role("button", name="Help", exact=True)
        help_button.press("Enter")
        drawer = page.get_by_role("dialog", name="Page documentation")
        expect(drawer.get_by_role("heading", level=2, name=title, exact=True)).to_be_focused()
        capture(f"{name}-help")
        page.keyboard.press("Escape")
        expect(drawer).to_be_hidden()
        expect(help_button).to_be_focused()

    return check


def add_first_key(page, password, check_page, audit, *, passwordless):
    page.get_by_role("link", name="Add a key").press("Enter")
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name="Confirm", exact=True).press("Enter")
    expect(page).to_have_url(reverse("mfa_add_webauthn"))
    field(page, "Name").fill("Office key")
    option = page.get_by_role("checkbox", name="Passwordless")
    page.keyboard.press("Tab")
    expect(option).to_be_focused()
    expect(option).to_have_accessible_description(re.compile("second factor.*passkey"))
    expect(option).not_to_be_checked()
    if passwordless:
        option.press("Space")
        expect(option).to_be_checked()
    audit.check("mfa_add_webauthn")
    check_page("add-passkey" if passwordless else "add-security-key", "Add a key")
    page.get_by_role("button", name="Add a key").press("Enter")
    expect(page).to_have_url(reverse("mfa_view_recovery_codes"))
    return page.get_by_label("Unused codes").input_value().splitlines()[0]


def test_staff_passkey_sign_in_confirm_rename_and_remove(page: Page, check_page, key_view):
    audit = Audit(page, key_view)
    Lab.objects.create(name="Example Reference Laboratory")
    password = token_urlsafe(18)
    user = make_user("alex", password, "admin")
    sign_in(page, user.username, password)
    page.get_by_role("button", name=re.compile(ACCOUNT)).press("Enter")
    page.get_by_role("link", name="Two-factor authentication").press("Enter")
    check_page("overview", "Two-factor authentication")
    add_first_key(page, password, check_page, audit, passwordless=True)
    sign_out(page, who=ACCOUNT)

    history = reverse("account-sign-ins")
    page.goto(history)
    check_page("sign-in", "Sign in")
    page.get_by_role("button", name="Use a passkey", exact=True).press("Enter")
    expect(page).to_have_url(history)
    current = page.get_by_role("row").filter(has_text="This browser")
    expect(current).to_contain_text(SignInFactor.PASSKEY.label)

    # A sign-in alone does not confirm a change. Leave the form open in a separate tab
    # and follow its confirmation link in the tab that has the virtual authenticator.
    settings_page = page.context.new_page()
    settings_page.set_viewport_size(key_view.viewport)
    settings_page.emulate_media(color_scheme=key_view.theme)
    settings_page.goto(reverse("security-settings"))
    settings_page.get_by_role("main").get_by_role("link", name="Staff", exact=True).press("Enter")
    dialog = settings_page.get_by_role("dialog", name="Edit staff session limits")
    reason = "Shared front desk."
    field(dialog, "Reason").fill(reason)
    field(dialog, "Sign out after no activity for").fill("20")
    confirm = dialog.get_by_role("link", name=USE_KEY)
    expect(confirm).to_have_attribute("target", "_blank")
    page.goto(confirm.get_attribute("href"))
    audit.check("mfa_reauthenticate_webauthn")
    check_page("confirm", "Confirm Access")
    page.get_by_role("button", name=USE_KEY).press("Enter")
    expect(page).to_have_url(reverse("mfa_index", query={"confirmed": 1}))
    expect(field(dialog, "Reason")).to_have_value(reason)
    field(dialog, "Your password").fill(password)
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(settings_page.get_by_text("Staff session limits saved.")).to_be_visible()
    settings_page.close()

    page.goto(reverse("mfa_index"))
    page.get_by_role("link", name="Manage keys").press("Enter")
    expect(page.get_by_role("row", name=re.compile("Office key"))).to_contain_text(
        "Passkey and second factor"
    )
    audit.check("mfa_list_webauthn")
    check_page("list", "Passkeys and security keys")
    page.get_by_role("link", name="Edit key name").press("Enter")
    audit.check("mfa_edit_webauthn")
    check_page("edit", "Edit key name")
    field(page, "Name").fill("Reception key")
    page.get_by_role("button", name="Save", exact=True).press("Enter")
    expect(page.get_by_role("main")).to_contain_text("Reception key")
    page.get_by_role("link", name="Remove key").press("Enter")
    audit.check("mfa_remove_webauthn")
    expect(page.get_by_role("main")).to_contain_text("Reception key")
    check_page("remove", "Remove key")
    page.get_by_role("button", name="Remove key").press("Enter")
    expect(page).to_have_url(reverse("mfa_list_webauthn"))
    expect(page.get_by_role("link", name="Add a key")).to_be_visible()
    assert not user.authenticator_set.exists()
    assert WEB_AUTHN_ROUTES <= page_routes("accounts")
    audit.finish(WEB_AUTHN_ROUTES)
    assert page.console_errors == []


def test_portal_required_security_key_and_recovery_after_cancel(page: Page, check_page, key_view):
    audit = Audit(page, key_view)
    Lab.objects.create(name="Example Reference Laboratory")
    password = token_urlsafe(18)
    client = Client.objects.create(name="Example Clinic")
    user = make_user("jordan", password, client=client)
    SecondFactorRule.objects.create(pk=1, portal=True, revision=1)
    destination = reverse("portal:request-list")
    page.goto(destination)
    sign_in(page, user.username, password, visit=False)
    expect(page).to_have_url(reverse("account-second-factor"))
    check_page("required", "Set up a second sign-in factor")
    code = add_first_key(page, password, check_page, audit, passwordless=False)
    page.get_by_role("link", name="Continue", exact=True).press("Enter")
    expect(page).to_have_url(destination)
    sign_out(page, who=ACCOUNT)

    history = reverse("account-sign-ins")
    page.goto(history)
    sign_in(page, user.username, password, visit=False)
    expect(page).to_have_url(reverse("mfa_authenticate"))
    audit.check("mfa_authenticate")
    check_page("challenge", "Two-Factor Authentication")
    key = page.get_by_role("button", name=USE_KEY)
    key.press("Enter")
    expect(page).to_have_url(history)
    current = page.get_by_role("row").filter(has_text="This browser")
    expect(current).to_contain_text(SignInFactor.PASSWORD_WEBAUTHN.label)
    sign_out(page, who=ACCOUNT)

    page.goto(history)
    sign_in(page, user.username, password, visit=False)
    expect(page).to_have_url(reverse("mfa_authenticate"))
    # The browser reports a dismissed prompt as NotAllowedError.
    page.evaluate("""() => {
        navigator.credentials.get = async () => { throw new DOMException('', 'NotAllowedError') }
    }""")
    key.press("Enter")
    expect(page.get_by_text("The key request did not finish.", exact=False)).to_be_visible()
    expect(key).to_be_focused()
    page.get_by_label(re.compile("recovery code", re.I)).fill(code)
    page.get_by_role("button", name=re.compile("^Sign in$", re.I)).press("Enter")
    expect(page).to_have_url(history)
    expect(current).to_contain_text(SignInFactor.PASSWORD_RECOVERY_CODE.label)
    assert page.console_errors == []
    audit.finish({"mfa_add_webauthn", "mfa_authenticate"})
