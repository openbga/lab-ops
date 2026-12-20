"""Validation on the signed-in Email addresses page."""

import re

import pytest
from django.urls import reverse

from clients.models import Client


@pytest.mark.parametrize("portal", [False, True], ids=["staff", "portal"])
@pytest.mark.parametrize("email", ["", "missing-domain"])
def test_add_email_errors_only_appear_on_the_add_form(client, make_user, portal, email):
    if portal:
        user = make_user("portal", client=Client.objects.create(name="Example Clinic"))
    else:
        user = make_user("staff", "admin")
    client.force_login(user)

    response = client.post(reverse("account_email"), {"action_add": "", "email": email})

    assert response.status_code == 200
    page = response.content.decode()
    forms = re.findall(r"<form\b.*?</form>", page, re.DOTALL)
    address_list = next(form for form in forms if 'name="action_primary"' in form)
    add = next(form for form in forms if 'name="action_add"' in form)
    assert user.email in address_list
    assert 'role="alert"' not in address_list
    assert add.count('role="alert"') == 1
    assert 'aria-invalid="true"' in add
    assert page.count("Check the highlighted field below.") == 1
    assert "Fields marked" not in address_list
    assert "Fields marked" in add
    if email:
        assert f'value="{email}"' in add
    assert list(user.emailaddress_set.values_list("email", flat=True)) == [user.email]
