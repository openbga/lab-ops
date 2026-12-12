"""Adjacent browser states for signed closing, including the archived facts."""

import re
from datetime import datetime

import pytest
from django.utils import timezone
from helpers import sign_in
from playwright.sync_api import expect
from test_capa import dialog_of
from test_review_signed_closing import (
    open_full_page,
    overview,
    panel_disclosure,
    sign,
)
from test_review_signed_closing import removed_action as removed_action
from test_signed_closing import ready_capa as ready_capa
from test_signed_closing import ready_nc as ready_nc

from accounts.models import User
from attachments.limits import human_size
from core import signoffs
from core.models import SignOff
from nonconformance import capa_services
from nonconformance.tests import test_files as file_cases

pytestmark = pytest.mark.django_db(transaction=True)


def check_contents_fit(area, width):
    # Check the text itself. A clipped child can leave the document's
    # scrollWidth unchanged even though some of its text cannot be read.
    over = area.evaluate(
        """(root, width) => {
            const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
            const outside = [];
            while (walker.nextNode()) {
                const node = walker.currentNode;
                if (!node.textContent.trim()) continue;
                const range = new Range();
                range.selectNodeContents(node);
                for (const rect of range.getClientRects()) {
                    if (rect.width && (rect.right > width + 1 || rect.left < -1)) {
                        outside.push(node.textContent.trim().slice(0, 60));
                        break;
                    }
                }
            }
            return outside;
        }""",
        width,
    )
    assert over == []


def test_removed_action_and_linked_capa_files_on_form_and_signed_disclosure(
    page, view, demo, ready_capa, ready_nc, removed_action
):
    signer = User.objects.get(username="demo_supervisor")
    ready_capa.refresh_from_db()
    title = "InstrumentComparison" * 7
    capa = capa_services.update_details(
        actor=User.objects.get(username="demo_admin"),
        capa=ready_capa,
        expected_revision=ready_capa.revision,
        title=title,
        problem=ready_capa.problem,
        origin=ready_capa.origin,
        reason="Use the log name.",
    )
    capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=User.objects.get(username="demo_admin"),
        capa=capa,
        expected_revision=capa.revision,
        nc=ready_nc,
    )
    files = []
    for size in (31, 1024, 1537):
        [item] = file_cases.add(
            signer,
            ready_nc,
            description="InstrumentReadout" * 8,
            files=[file_cases.log_file(f"shift-{size}.txt", b"R" * size)],
        )
        files.append(item)
    file_cases.withdraw(signer, files[-1])
    sign_in(page, signer.username, demo.password)
    for record, paths, label in (
        (ready_nc, "nonconformances", "nonconformance"),
        (capa, "capas", "CAPA"),
    ):
        detail = f"/quality/{paths}/{record.pk}/"
        open_full_page(page, detail + "close/")
        full = page.get_by_role("group", name="What you sign")
        before = full.inner_text()
        check_contents_fit(full, view.viewport["width"])
        page.goto(detail)
        page.get_by_role("link", name=f"Close {label}", exact=True).click()
        dialog = dialog_of(page)
        preview = dialog.get_by_role("group", name="What you sign")
        assert preview.inner_text() == before
        assert dialog.locator(".modal-body").evaluate("el => el.scrollWidth <= el.clientWidth")
        check_contents_fit(preview, view.viewport["width"])
        sign(dialog, "Reviewed the archived instrument log.", demo.password)
        expect(dialog).to_be_hidden()
        archived = panel_disclosure(overview(page), 1)
        check_contents_fit(archived, view.viewport["width"])
        stored = signoffs.signed(SignOff.objects.get(pk=record.closings.get().sign_off_id))[
            "record"
        ]
        if paths == "capas":
            action = next(a for a in stored["actions"] if a["id"] == removed_action.pk)
            expected = [
                action["done_when"],
                action["due_on"],
                action["extended"]["first_due_on"],
                action["removed"]["reason"],
                action["removed"]["by"]["name"],
            ]
            for moment in (action["removed"]["at"], stored["capa"]["raised_at"]):
                expected.append(
                    timezone.localtime(datetime.fromisoformat(moment)).strftime("%Y-%m-%d %H:%M")
                )
            expect(archived.locator("s")).to_contain_text(action["description"])
            for value in expected:
                assert value in before and value in archived.inner_text()
        else:
            assert title in before
            expect(archived).to_contain_text(title)
            for item in files:
                signed = next(row for row in stored["files"] if row["id"] == item.pk)
                assert signed["size"] == item.size and signed["withdrawn"] == (item == files[-1])
                row = archived.get_by_role("listitem").filter(has_text=item.original_name)
                for value in (item.original_name, human_size(item.size), item.sha256):
                    assert value in before and value in row.inner_text()
                exact = re.compile(rf"\b(?:{item.size}|{item.size:,}) bytes\b")
                assert exact.search(before) and exact.search(row.inner_text())
                assert row.locator("s").count() == int(signed["withdrawn"])
