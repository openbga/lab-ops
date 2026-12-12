"""Scan conditional and error pages with inert contexts and the production stylesheet."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from accessibility import Audit, page_routes
from allauth.account.forms import ConfirmLoginCodeForm
from allauth.mfa.recovery_codes.forms import GenerateRecoveryCodesForm
from allauth.mfa.totp.forms import ActivateTOTPForm, DeactivateTOTPForm
from django import forms
from django.contrib.auth.models import AnonymousUser
from django.template.loader import render_to_string
from django.urls import resolve, reverse
from playwright.sync_api import expect
from test_accessibility_accounts import CONDITIONAL

from accounts.compromised import NewPasswordForm
from accounts.forms import (
    MFAAuthenticateForm,
    MFAReauthenticateForm,
    ResetPasswordKeyForm,
    SetPasswordForm,
)
from accounts.models import User
from assistants.connection_forms import ConsentForm
from core.forms import StyledForm
from core.lab_profile_forms import GroupedForm

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.confirmation]

EXAMPLE_EMAIL = "operator@example.invalid"
EXAMPLE_KEY = "display-only"


class ActivateDisplayForm(forms.Form):
    # The production form's constructor prepares a working authenticator. Use its declared
    # field for rendering with a placeholder image and text that cannot enroll anything.
    code = ActivateTOTPForm.base_fields["code"]
    secret = "Example setup text"


class ConsentDisplayForm(GroupedForm, StyledForm, forms.Form):
    # Reuse the presentation fields without constructing a consent or identity check.
    approval = ConsentForm.base_fields["approval"]
    text = ConsentForm.base_fields["text"]
    groups = (("Additional fields (optional)", ["text"]),)


@dataclass(frozen=True)
class Example:
    template: str
    heading: str
    role: str
    name: str
    context: dict = field(default_factory=dict)
    signed_in: bool = False
    url_kwargs: dict | None = None
    status: int = 200


def examples(user):
    reset_path = {"uidb36": "0", "key": EXAMPLE_KEY}
    return {
        "account_confirm_email": Example(
            "account/email_confirm.html",
            "Confirm Email Address",
            "button",
            "Confirm",
            {
                "can_confirm": True,
                "confirmation": SimpleNamespace(
                    key=EXAMPLE_KEY, email_address=SimpleNamespace(user=user, email=EXAMPLE_EMAIL)
                ),
            },
            url_kwargs={"key": EXAMPLE_KEY},
        ),
        "account_confirm_login_code": Example(
            "account/confirm_login_code.html",
            "Enter Sign-In Code",
            "button",
            "Confirm",
            {"email": EXAMPLE_EMAIL, "verify_form": ConfirmLoginCodeForm(), "can_resend": True},
        ),
        "account_reset_password_from_key": Example(
            "account/password_reset_from_key.html",
            "Change Password",
            "button",
            "Change Password",
            {
                "action_url": reverse("account_reset_password_from_key", kwargs=reset_path),
                "form": ResetPasswordKeyForm(user=user),
            },
            url_kwargs=reset_path,
        ),
        "account_set_password": Example(
            "account/password_set.html",
            "Set Password",
            "button",
            "Set Password",
            {"form": SetPasswordForm(user=user)},
            signed_in=True,
        ),
        "account-new-password": Example(
            "accounts/new_password.html",
            "Choose a new password",
            "button",
            "Save new password",
            {
                "page_title": "Choose a new password",
                "form": NewPasswordForm(user, initial={"mark": 0}),
                "marked_at": datetime(2026, 11, 18, 13, tzinfo=UTC),
            },
            signed_in=True,
        ),
        "account-second-factor": Example(
            "accounts/second_factor_required.html",
            "Set up a second sign-in factor",
            "link",
            "Set up authenticator app",
            {
                "page_title": "Set up a second sign-in factor",
                "reasons": ("laboratory staff",),
            },
            signed_in=True,
        ),
        "mfa_activate_totp": Example(
            "mfa/totp/activate_form.html",
            "Activate Authenticator App",
            "button",
            "Activate",
            {
                "form": ActivateDisplayForm(),
                "totp_svg_data_uri": (
                    "data:image/svg+xml,%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20"
                    "width='144'%20height='144'%3E%3Crect%20width='144'%20height='144'/%3E%3C/svg%3E"
                ),
            },
            signed_in=True,
        ),
        "mfa_authenticate": Example(
            "mfa/authenticate.html",
            "Two-Factor Authentication",
            "button",
            "Sign In",
            {"form": MFAAuthenticateForm(user=user)},
        ),
        "mfa_deactivate_totp": Example(
            "mfa/totp/deactivate_form.html",
            "Deactivate Authenticator App",
            "button",
            "Deactivate",
            {"form": DeactivateTOTPForm(authenticator=None)},
            signed_in=True,
        ),
        "mfa_generate_recovery_codes": Example(
            "mfa/recovery_codes/generate.html",
            "Recovery Codes",
            "button",
            "Generate",
            {"form": GenerateRecoveryCodesForm(user=user), "unused_code_count": 2},
            signed_in=True,
        ),
        "mfa_reauthenticate": Example(
            "mfa/reauthenticate.html",
            "Confirm Access",
            "button",
            "Confirm",
            {
                "form": MFAReauthenticateForm(user=user),
                "reauthentication_alternatives": (
                    SimpleNamespace(url=reverse("account_reauthenticate"), description="Password"),
                ),
            },
            signed_in=True,
        ),
        "mfa_view_recovery_codes": Example(
            "mfa/recovery_codes/index.html",
            "Recovery Codes",
            "textbox",
            "Unused codes",
            {
                "unused_codes": ("example-01", "example-02"),
                "total_count": 10,
                "can_view_codes": True,
                "can_download_codes": True,
                "can_generate_codes": True,
                "second_factor_continue": True,
            },
            signed_in=True,
        ),
        "assistants:authorize": Example(
            "assistants/consent.html",
            "Connect an assistant",
            "button",
            "Approve connection",
            {
                "page_title": "Connect an assistant",
                "assistant": SimpleNamespace(name="Example Assistant", client_id="example-only"),
                "destination": "assistant.example.invalid",
                "policy": SimpleNamespace(lifetime_days=30, idle_days=7),
                "offer": SimpleNamespace(descriptions=("Your account", "Ticket facts")),
                "form": ConsentDisplayForm(),
                "not_confirming": True,
            },
            signed_in=True,
        ),
    }


ERRORS = {
    "error:400": Example(
        "400.html", "The request could not be accepted", "link", "Go to your home page", status=400
    ),
    "error:403": Example(
        "403.html",
        "You do not have access to this page",
        "link",
        "Go to your home page",
        signed_in=True,
        status=403,
    ),
    "error:403-csrf": Example(
        "403.html",
        "The form could not be submitted",
        "link",
        "Go to your home page",
        {"csrf_failure": True, "kept": True},
        signed_in=True,
        status=403,
    ),
    "error:404": Example("404.html", "Page not found", "link", "Go to your home page", status=404),
    "error:500": Example(
        "500.html", "Something went wrong", "link", "Go to your home page", status=500
    ),
}


def test_conditional_and_error_pages_accessibility(page, view, rf, live_server, settings):
    audit = Audit(page, view)
    user = User(pk=0, username="example-operator", first_name="Example", last_name="Operator")
    expected = (page_routes("accounts") & set(CONDITIONAL)) | {"assistants:authorize"}
    samples = examples(user)
    assert samples.keys() == expected

    documents = {}
    static_root = live_server.url + settings.STATIC_URL

    def serve_example(route):
        # Keep navigation and form submissions off the application. Only GETs for these
        # documents and their same-origin static assets are allowed through this browser.
        url = route.request.url
        if route.request.method == "GET" and url in documents:
            status, html = documents[url]
            route.fulfill(status=status, content_type="text/html; charset=utf-8", body=html)
        elif route.request.method == "GET" and url.startswith(static_root):
            route.continue_()
        else:
            route.abort()

    page.route("**/*", serve_example)
    for index, (name, sample) in enumerate((samples | ERRORS).items()):
        test_path = f"/__accessibility_example__/{index}/"
        url = live_server.url + test_path
        request = None  # Django renders the 500 page without a request.
        if sample.status != 500:
            path = reverse(name, kwargs=sample.url_kwargs) if sample.status == 200 else test_path
            request = rf.get(path, HTTP_HOST=urlsplit(live_server.url).netloc)
            if sample.status == 200:
                request.resolver_match = resolve(path)
            request.user = user if sample.signed_in else AnonymousUser()
            request.vr_password_change_pending = name == "account-new-password"
            request.vr_second_factor_pending = name == "account-second-factor"
        html = render_to_string(
            sample.template, {"csrf_token": EXAMPLE_KEY, **sample.context}, request=request
        )
        documents[url] = (sample.status, html)
        response = page.goto(url)
        assert response is not None and response.status == sample.status, name
        stylesheet = page.locator(f'link[href="{settings.STATIC_URL}css/app.css"]')
        assert stylesheet.evaluate("link => Boolean(link.sheet?.cssRules.length)"), name
        main = page.get_by_role("main")
        expect(main.get_by_role("heading", level=1)).to_have_text(sample.heading)
        control = main.get_by_role(sample.role, name=sample.name, exact=True)
        expect(control).to_be_visible()
        if sample.role == "button":
            expect(control).to_have_attribute("type", "submit")
            assert control.evaluate("button => button.form !== null"), name
        audit.check_rendered(name)

    audit.finish(expected | ERRORS.keys())
