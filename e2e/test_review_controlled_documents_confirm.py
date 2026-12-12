"""Keyboard and pointer behavior of refused steps on an already-open version form."""

import pytest
from conftest import DESKTOP, NARROW
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from signing_helpers import fill_signature

from accounts.models import User
from documents.models import Version

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(params=[True, False], ids=["dialog", "full-page"])
def browser_context_args(request, browser_context_args):
    return {**browser_context_args, "java_script_enabled": request.param}


@pytest.fixture
def waiting_form(page, demo, browser_context_args):
    """One browser is left on the form, another signed-in client finishes the version."""
    dialog = browser_context_args["java_script_enabled"]
    page.set_viewport_size(NARROW if dialog else DESKTOP)
    sign_in(page, "demo_technical", demo.password)
    version = Version.objects.select_related("document").get(
        document__number="SOP-CHEM-012", state="in_review"
    )
    manager = User.objects.get(username="demo_supervisor")
    colleague = Client()
    colleague.force_login(manager)

    def open_steps(first, second):
        ids = (version.document_id, version.pk)
        first_url = reverse(f"documents:version-{first}", args=ids)
        assert page.goto(first_url).status == 200
        scope = page.get_by_role("dialog" if dialog else "main")
        expect(scope.get_by_role("heading", level=1)).to_be_visible()

        other_url = reverse(f"documents:version-{second}", args=ids)
        if second == "approve":
            approver = User.objects.get(username="demo_client_services")
            colleague.force_login(approver)
            approver.user_permissions.add(
                Permission.objects.get(
                    content_type__app_label="accounts", codename="approve_procedures"
                )
            )
        other_form = colleague.get(other_url)
        assert other_form.status_code == 200
        data = {f.name: f.value() for f in other_form.context["form"].hidden_fields()}
        if second == "approve":
            data["reason"] = "Reviewed the current version and its changes."
            data["confirm_username"] = approver.username
            data["confirm_password"] = demo.password
        else:
            data["reason"] = "Synthetic revision superseded."
        assert colleague.post(other_url, data).status_code == 302
        version.refresh_from_db()
        return scope, version, first_url

    return open_steps


def test_approver_return_redraw_only_offers_actions_still_available(waiting_form, demo):
    scope, version, _ = waiting_form("return", "approve")
    assert version.state == "approved"
    signature = version.approval_id
    assert signature is not None
    reason = "Synthetic correction needed."
    field(scope, "Reason").fill(reason)
    fill_signature(scope, "demo_technical", demo.password)
    withdraw = scope.get_by_role("button", name="Sign return", exact=True)
    withdraw.click()
    expect(scope).to_contain_text("Only a version in review is returned.")
    expect(scope.locator("dl.vr-facts")).to_contain_text("Approved")
    expect(scope.get_by_role("link", name="Cancel", exact=True)).to_be_visible()
    version.refresh_from_db()
    assert version.state == "approved" and version.approval_id == signature
    expect(withdraw).to_have_count(0)


def test_withdrawn_version_cannot_submit_the_redrawn_approval_with_enter(page, demo, waiting_form):
    scope, version, path = waiting_form("approve", "withdraw")
    assert version.state == "withdrawn"
    password = field(scope, "Your password")
    field(scope, "Reason").fill("Reviewed the file and change summary.")
    fill_signature(scope, "demo_technical", demo.password)
    submit = scope.get_by_role("button", name="Sign approval", exact=True)
    submit.click()
    expect(scope).to_contain_text("Only a version in review is approved.")
    expect(submit).to_have_count(0)
    expect(scope.get_by_role("link", name="Cancel", exact=True)).to_be_visible()
    repeat_posts = []
    page.on(
        "request",
        lambda request: (
            repeat_posts.append(request.method)
            if request.method == "POST" and request.url.endswith(path)
            else None
        ),
    )
    if password.count() and password.is_visible() and password.is_enabled():
        fill_signature(scope, "demo_technical", demo.password)
        password.press("Enter")
        page.wait_for_load_state("networkidle")
    version.refresh_from_db()
    assert version.state == "withdrawn" and version.approval_id is None
    assert not repeat_posts, "Enter submitted the withdrawn version's signing form again"


@pytest.mark.parametrize("browser_context_args", [True], ids=["enhanced"], indirect=True)
@pytest.mark.parametrize("width", [390, 1280])
def test_older_approval_with_a_long_signer_name_fits_its_versions_table(
    page, demo, browser_context_args, width
):
    from documents import services

    page.set_viewport_size({"width": width, "height": 860})
    signer = User.objects.get(username="demo_technical")
    signer.last_name = "Synthetic" + "Long" * 20
    signer.save(update_fields=["last_name"])
    manager = User.objects.get(username="demo_supervisor")
    version = Version.objects.select_related("document").get(
        document__number="SOP-CHEM-012", state="in_review"
    )
    document = version.document
    sign_in(page, manager.username, demo.password)
    detail = reverse("documents:detail", args=[document.pk])
    assert page.goto(detail).status == 200
    versions = page.locator("table[aria-labelledby='versions-heading']")

    def dimensions():
        return versions.evaluate(
            """table => {
                const wrap = table.closest(".vr-table-wrap");
                return {needed: wrap.scrollWidth, available: wrap.clientWidth};
            }"""
        )

    before = dimensions()
    assert before["needed"] <= before["available"] + 1, before
    services.approve_version(
        actor=signer,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="Checked the draft and its file.",
    )
    document.refresh_from_db()
    services.withdraw_version(
        actor=manager,
        document=document,
        version_id=version.pk,
        reason="Synthetic approved version superseded.",
        expected_revision=document.revision,
    )
    page.reload()
    row = versions.get_by_role("row").filter(
        has=page.get_by_role("rowheader", name=version.label, exact=True)
    )
    approved = row.locator("td").filter(has_text=signer.get_full_name())
    expect(approved).to_be_visible()
    after = dimensions()
    assert after["needed"] <= after["available"] + 1, after
