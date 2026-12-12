"""A portal user finds and downloads the signed help file at phone and desktop widths."""

# ruff: noqa: F811 - shared document fixtures
from pathlib import Path

import pytest
from helpers import sign_in
from playwright.sync_api import expect
from test_phone_layout import check, open_filter_sheet

from documents.tests.conftest import (  # noqa: F401
    PASSWORD,
    lead,
    make_user,
    module_on,
    portal,
    team,
)
from documents.tests.test_client_instructions import approver, help_file, published  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def test_portal_help_download(page, view, request, portal, published):
    sign_in(page, portal.username, PASSWORD)
    widths = (360, 430) if view.phone else (1280,)
    for width in widths:
        page.set_viewport_size({"width": width, "height": 860})
        page.goto("/portal/")
        main = page.get_by_role("main")
        main.get_by_role("link", name="Instructions", exact=True).press("Enter")
        expect(main.get_by_role("heading", level=1, name="Instructions")).to_be_visible()
        link = main.get_by_role("link", name=f"Download {published.document.number}")
        expect(link).to_be_visible()
        expect(main.get_by_text(published.document.title, exact=True)).to_be_visible()
        if view.phone:
            problems = []
            check(page, "Instructions", problems)
            assert not problems
        else:
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if output := request.config.getoption("--screenshots-dir"):
            directory = Path(output)
            directory.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=directory / f"instructions-{width}-{view.theme}.png")
    toolbar = open_filter_sheet(page) if view.phone else main
    toolbar.get_by_role("searchbox").fill("desk")
    toolbar.get_by_role("button", name="Apply", exact=True).press("Enter")
    expect(main.get_by_text("Search: desk").filter(visible=True)).to_be_visible()
    with page.expect_download() as download:
        link.press("Enter")
    assert download.value.suggested_filename == published.download_name
    assert download.value.path().read_bytes() == bytes(help_file().data)
    assert not page.console_errors
