"""Scan Django administration pages with a synthetic deployment owner."""

import pytest
from accessibility import Audit, page_routes
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from conftest import demo_password
from django.contrib.auth.models import Group
from django.urls import reverse
from helpers import make_user
from test_staff_sso import configure_provider

from accounts.models import User
from core.models import Lab

pytestmark = pytest.mark.django_db(transaction=True)


def test_django_administration_accessibility(page, view, settings):
    configure_provider(settings)
    lab = Lab.objects.create(name="Example Reference Laboratory")
    laboratory_admin, _ = Group.objects.get_or_create(name="admin")
    password = demo_password()
    owner = User.objects.create_superuser(
        username="e2e_owner", email="owner@example.invalid", password=password
    )
    owner.groups.add(laboratory_admin)

    account = make_user("e2e_supervisor", password, "supervisor")
    email = EmailAddress.objects.create(user=account, email=account.email, primary=True)
    # The admin presents only authenticator metadata. This example needs no enrollment data.
    authenticator = Authenticator.objects.create(
        user=account, type=Authenticator.Type.TOTP, data={}
    )

    audit = Audit(page, view)
    audit.sign_in(owner.username, password)

    detail_pages = {
        "admin:account_emailaddress_change": email.pk,
        "admin:account_emailaddress_history": email.pk,
        "admin:accounts_user_change": account.pk,
        "admin:accounts_user_compromised": account.pk,
        "admin:accounts_user_deactivate": account.pk,
        "admin:accounts_user_history": account.pk,
        "admin:accounts_user_sessions": account.pk,
        "admin:accounts_user_staff_identity": account.pk,
        "admin:auth_group_change": laboratory_admin.pk,
        "admin:auth_group_history": laboratory_admin.pk,
        "admin:auth_user_password_change": account.pk,
        "admin:core_lab_change": lab.pk,
        "admin:core_lab_history": lab.pk,
        "admin:mfa_authenticator_change": authenticator.pk,
        "admin:mfa_authenticator_delete": authenticator.pk,
        "admin:mfa_authenticator_history": authenticator.pk,
    }
    for route, pk in detail_pages.items():
        audit.visit(route, reverse(route, args=[pk]))

    app_list = "admin:app_list"
    for label in ("account", "accounts", "auth", "core", "mfa"):
        audit.visit(app_list, reverse(app_list, kwargs={"app_label": label}))

    routes = page_routes("admin")
    logout = "admin:logout"
    for route in sorted(routes - detail_pages.keys() - {app_list, logout}):
        audit.visit(route)

    # Django displays the signed-out page as the response to the navigation form.
    logout_url = reverse(logout)
    with page.expect_response(
        lambda response: response.url.endswith(logout_url) and response.request.method == "POST"
    ) as signed_out:
        page.get_by_role("button", name="Log out", exact=True).click()
    assert signed_out.value.status == 200
    page.wait_for_url(f"**{logout_url}")
    audit.check(logout)
    audit.finish(routes)
