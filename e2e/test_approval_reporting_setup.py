"""Choose the number to total on new tickets through the ordinary ticket form editor."""

import secrets
from pathlib import Path

import pytest
from django.urls import reverse
from helpers import field, make_user, native_select, pick, sign_in
from playwright.sync_api import expect
from test_documentation import help_article, open_help

from request_forms.models import FieldKind, RequestTemplate
from taxonomy.models import RequestCategory

pytestmark = pytest.mark.django_db(transaction=True)


def test_choose_number_for_approval_totals(page, view, request):
    password = secrets.token_urlsafe(20)
    actor = make_user("totals_admin", password, "admin")
    group = RequestCategory.objects.create(key="orders", name="Orders")
    category = RequestCategory.objects.create(key="shipping", name="Shipping", parent=group)
    template = RequestTemplate.objects.create(
        key="shipping", name="Request shipping", category=category, offered_in_portal=False
    )
    number = template.fields.create(key="boxes", label="Boxes", kind=FieldKind.NUMBER)
    sign_in(page, actor.username, password)
    page.goto(reverse("request_forms:template-detail", args=[template.pk]))
    output = request.config.getoption("--screenshots-dir")
    edit = page.get_by_role("link", name="Edit form", exact=True)
    edit.press("Enter")
    label = "Number field for approval totals"
    open_help(page)
    expect(help_article(page)).to_contain_text(label)
    page.get_by_role("button", name="Close documentation").click()
    choice = field(page, label)
    pick(choice, str(number.pk))
    for width in (360, 430) if view.phone else (1280, 1366):
        page.set_viewport_size({**view.viewport, "width": width})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        if output:
            directory = Path(output)
            directory.mkdir(parents=True, exist_ok=True)
            choice.scroll_into_view_if_needed()
            page.screenshot(path=directory / f"setup-{width}-{view.theme}.png")
    submit = page.get_by_role("button", name="Save changes")
    submit.click()
    reason = field(page, "Reason for change")
    expect(reason).to_be_focused()
    expect(native_select(choice)).to_have_value(str(number.pk))
    reason.fill("Count requested boxes.")
    submit.click()
    expect(page.locator(".vr-facts")).to_contain_text("Boxes (boxes)")
    edit.press("Enter")
    expect(native_select(choice)).to_have_value(str(number.pk))
    page.get_by_role("link", name="Cancel", exact=True).press("Enter")
    expect(edit).to_be_visible()
    assert page.console_errors == []
