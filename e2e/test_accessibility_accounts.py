"""Scan public entrance pages and the account pages in the staff and portal shells."""

import pytest
from accessibility import Audit, page_routes
from playwright.sync_api import expect

from core.models import RevealConfirmationRule
from locations.models import PerformingLaboratory

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.confirmation]

CONDITIONAL = {
    # allauth account views require an outstanding confirmation, reset, or sign-in flow.
    "account_confirm_email": "A valid email confirmation link is needed to display the form.",
    "account_confirm_login_code": "Without a pending code request, allauth redirects.",
    "account_reset_password_from_key": "A valid password reset link is needed to display the form.",
    "account_set_password": "Allauth redirects accounts with a usable password to Change password.",
    # The project routes only show these screens while the account has to take the next step.
    "account-new-password": "Without a marked password, the view redirects to the dashboard.",
    "account-second-factor": "Without required enrollment pending, the view redirects.",
    # allauth MFA views depend on setup, enrollment or a pending sign-in.
    "mfa_activate_totp": "Opening the form generates and displays authenticator setup material.",
    "mfa_authenticate": "Without a pending MFA sign-in stage, allauth redirects to sign in.",
    "mfa_deactivate_totp": "The view requires an enrolled authenticator.",
    "mfa_generate_recovery_codes": "The usual journey requires MFA setup and reauthentication.",
    "mfa_reauthenticate": "Allauth redirects password-only accounts to password confirmation.",
    "mfa_view_recovery_codes": "The view requires recovery codes and can display them.",
}

STAFF_MENU_LINKS = {
    "Change password": "account_change_password",
    "Email addresses": "account_email",
    "Two-factor authentication": "mfa_index",
    "Time zone": "account-time-zone",
    "Sign-in history": "account-sign-ins",
}


def open_account_menu(page, view, desktop_name):
    toggle = page.get_by_role("button", name="Account" if view.phone else desktop_name, exact=True)
    toggle.focus()
    toggle.press("Enter")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    return toggle, page.locator(".dropdown-menu.show").filter(
        has=page.get_by_role("button", name="Sign out", exact=True)
    )


def test_account_pages_accessibility(page, view, demo, settings):
    audit = Audit(page, view)
    conditional = set(CONDITIONAL)

    audit.visit("account_login")
    page.get_by_role("link", name="Forgot your password?").click()
    audit.check("account_reset_password")
    if settings.ACCOUNT_LOGIN_BY_CODE_ENABLED:
        page.go_back()
        page.get_by_role("link", name="Email me a sign-in code").click()
        audit.check("account_request_login_code")
    else:
        # The router only mounts this page when the deployment has an outgoing mail backend.
        conditional.add("account_request_login_code")
    for route in (
        "account_reset_password_done",
        "account_reset_password_from_key_done",
        "account_email_verification_sent",
        "account_inactive",
        "account_signup",  # The public route shows the closed-signup information page.
    ):
        audit.visit(route)

    # These two screens are available where the laboratory uses the corresponding options.
    PerformingLaboratory.objects.create(code="WEST", name="Example West Laboratory")
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True)

    audit.sign_in("demo_admin", demo.password)
    _, menu = open_account_menu(page, view, "Demo Administrator")
    menu.get_by_role("link", name="Where you are signed in", exact=True).click()
    audit.check("account-sessions")

    toggle, menu = open_account_menu(page, view, "Demo Administrator")
    first_link = menu.get_by_role("link", name="Change password", exact=True)
    expect(first_link).to_be_visible()
    audit.check("account-sessions")
    first_link.focus()
    first_link.press("Escape")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(toggle).to_be_focused()

    for label, route in STAFF_MENU_LINKS.items():
        _, menu = open_account_menu(page, view, "Demo Administrator")
        menu.get_by_role("link", name=label, exact=True).click()
        audit.check(route)

    for route in ("account_reauthenticate", "account_logout", "account-confirm-reveal"):
        audit.visit(route)

    audit.sign_in("demo_client", demo.password)
    _, menu = open_account_menu(page, view, "Demo Family Clinic")
    menu.get_by_role("link", name="Where you are signed in", exact=True).click()
    _, menu = open_account_menu(page, view, "Demo Family Clinic")
    audit.check("account-sessions")
    menu.get_by_role("link", name="Sign-in history", exact=True).click()
    audit.check("account-sign-ins")

    audit.finish(page_routes("accounts") - conditional)
