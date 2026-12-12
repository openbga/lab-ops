"""Check which signed details people can read, and where the full document number fits."""

import re
from datetime import datetime

import pytest
from conftest import NARROW
from django.urls import reverse
from django.utils import timezone
from helpers import sign_in
from playwright.sync_api import expect

from accounts.models import User
from attachments.inspection import inspect_bytes
from documents import services
from documents.models import Document
from documents.sample import text_pdf

pytestmark = pytest.mark.django_db(transaction=True)
NUMBER = "W" * 40


@pytest.fixture
def document(demo):
    return services.create_document(
        actor=User.objects.get(username="demo_supervisor"),
        number=NUMBER,
        title="First signed title",
        doc_type="form",
        owner_team=Document.objects.get(number="SOP-CHEM-012").owner_team,
    )


def draft(document, manager, label):
    document.refresh_from_db()
    return services.add_version(
        actor=manager,
        document=document,
        label=label,
        change_summary=f"Synthetic revision {label}.",
        upload=inspect_bytes("sample.pdf", text_pdf(["Synthetic calibration record", label])),
        expected_revision=document.revision,
    )


def advance(document, actor, action, **kwargs):
    document.refresh_from_db()
    return action(actor=actor, document=document, expected_revision=document.revision, **kwargs)


def number_bounds(locator):
    """Measure the painted text fragments, including plain text inside a long paragraph."""
    expect(locator).to_be_visible()
    return locator.evaluate(
        """(el, text) => {
            const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            let node;
            while ((node = walker.nextNode())) {
                const start = node.data.indexOf(text);
                if (start < 0) continue;
                const range = document.createRange();
                range.setStart(node, start);
                range.setEnd(node, start + text.length);
                return [...range.getClientRects()].map(
                    r => [Math.round(r.left), Math.round(r.right)]
                );
            }
            return [];
        }""",
        NUMBER,
    )


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("surface", ["dialog", "full-page"])
def test_full_document_number_fits_every_phone_surface(page, demo, document, theme, surface):
    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme=theme)
    if surface == "full-page":
        # Leave the shared theme script enabled, so the server-rendered form can actually be
        # measured in dark colours. The adopted suite also runs with all JavaScript disabled.
        page.route("**/js/form-dialog.js", lambda route: route.fulfill(body=""))

    manager = User.objects.get(username="demo_supervisor")
    signer = User.objects.get(username="demo_technical")
    sign_in(page, manager.username, demo.password)
    outside = {}

    def check(name, locator):
        fragments = number_bounds(locator)
        assert fragments, name
        if any(left < -1 or right > NARROW["width"] + 1 for left, right in fragments):
            outside[name] = fragments

    assert page.goto(reverse("documents:list")).status == 200
    assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == theme
    link = page.get_by_role("link", name=NUMBER, exact=True)
    check("list row", link)
    link.click()
    check("heading", page.get_by_role("heading", level=1))
    check("record breadcrumb", page.get_by_role("navigation", name="Breadcrumb"))
    check("details", page.get_by_role("region", name=re.compile("^Details")).locator("dl"))
    check("record footer", page.locator("footer.vr-record-foot"))

    def form(route, version=None):
        ids = [document.pk, version.pk] if version else [document.pk]
        assert page.goto(reverse(f"documents:{route}", args=ids)).status == 200
        scope = page.get_by_role("dialog") if surface == "dialog" else page.get_by_role("main")
        expect(scope.get_by_role("heading", level=1)).to_be_visible()
        check(f"{route} document fact", scope.locator("dl.vr-facts"))
        if surface == "full-page":
            check(f"{route} breadcrumb", scope.get_by_role("navigation", name="Breadcrumb"))
        return scope

    form("edit")
    form("retire")
    form("version-add")
    version = draft(document, manager, "1")
    form("version-submit", version)
    form("version-withdraw", version)
    advance(
        document,
        manager,
        services.submit_version,
        version_id=version.pk,
        reason="The synthetic draft is ready for approval.",
    )
    page.context.clear_cookies()
    sign_in(page, signer.username, demo.password)
    scope = form("version-approve", version)
    check("sign-off statement", scope.get_by_text(re.compile(r"^You sign version ")))
    advance(
        document,
        signer,
        services.approve_version,
        version_id=version.pk,
        reason="Checked the draft and its file.",
    )
    page.context.clear_cookies()
    sign_in(page, manager.username, demo.password)
    form("version-schedule", version)
    assert not outside, outside


def test_signed_number_and_title_remain_readable_for_older_versions(page, demo, document, view):
    manager = User.objects.get(username="demo_supervisor")
    signer = User.objects.get(username="demo_technical")
    sign_in(page, manager.username, demo.password)
    detail = reverse("documents:detail", args=[document.pk])

    def approve(label):
        version = draft(document, manager, label)
        advance(
            document,
            manager,
            services.submit_version,
            version_id=version.pk,
            reason="The synthetic draft is ready for approval.",
        )
        return advance(
            document,
            signer,
            services.approve_version,
            version_id=version.pk,
            reason="Checked the draft and its file.",
        )

    def rename(title):
        advance(
            document,
            manager,
            services.edit_document,
            title=title,
            owner_team=document.owner_team,
            reason="Clarify the register title.",
        )

    def effective(version):
        advance(
            document,
            manager,
            services.schedule_version,
            version_id=version.pk,
            effective_from=timezone.localdate(),
            reason="Release the approved synthetic version.",
        )

    def signed_as(scope, title):
        return scope.get_by_text(f"{NUMBER} {title}", exact=True)

    def fits(scope):
        fragments = number_bounds(signed_as(scope, first_title))
        assert fragments
        assert all(0 <= left < right <= view.viewport["width"] + 1 for left, right in fragments)

    first_title = document.title
    first = approve("1")
    rename("Second signed title")
    assert page.goto(detail).status == 200
    on_way = page.get_by_role("region", name=re.compile("^Version on its way"))
    expect(on_way).to_contain_text("Signed as")
    fits(on_way)
    effective(first)
    page.reload()
    fits(page.get_by_role("region", name=re.compile("^Version in effect")))

    second_title = "Second signed title"
    second = approve("2")
    advance(
        document,
        manager,
        services.withdraw_version,
        version_id=second.pk,
        reason="Synthetic revision superseded before scheduling.",
    )
    rename("Third signed title")
    effective(approve("3"))
    rename("Current register title")
    page.reload()
    table = page.get_by_role("table", name=re.compile("^All versions"))
    hidden = []
    for version, title, status in (
        (first, first_title, "Retired"),
        (second, second_title, "Withdrawn"),
    ):
        row = table.get_by_role("row").filter(
            has=page.get_by_role("rowheader", name=version.label, exact=True)
        )
        expect(row).to_contain_text(status)
        # Earlier versions have no panel of their own. The row offers a download of the
        # original file and the Approved cell holds its sign-off details.
        signed = signed_as(row, title)
        approved_cell = row.locator("td").filter(has=signed_as(page, title))
        expect(approved_cell).to_contain_text(version.approval.signer_roles)
        approved_time = approved_cell.locator("time")
        assert (
            datetime.fromisoformat(approved_time.get_attribute("datetime"))
            == version.approval.signed_at
        )
        if not all(element.is_visible() for element in (signed, approved_cell, approved_time)):
            hidden.append(status)
            continue
        fragments = number_bounds(signed)
        assert fragments
        assert all(0 <= left < right <= view.viewport["width"] + 1 for left, right in fragments)
    assert not hidden, f"Approval details hidden for {hidden}"
