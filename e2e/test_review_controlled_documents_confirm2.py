"""Long signer names on the controlled document's current and upcoming approval panels."""

import re

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import sign_in
from playwright.sync_api import expect

from accounts.models import User
from documents import services
from documents.models import Version

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_long_signer_name_wraps_in_upcoming_and_current_approval_panels(page, demo, theme):
    signer = User.objects.get(username="demo_technical")
    signer.last_name = "Synthetic" + "Long" * 34
    signer.save(update_fields=["last_name"])
    manager = User.objects.get(username="demo_supervisor")
    version = Version.objects.select_related("document").get(
        document__number="SOP-CHEM-012", state="in_review"
    )
    document = version.document
    services.approve_version(
        actor=signer,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="Checked the draft and its file.",
    )
    page.emulate_media(color_scheme=theme)
    sign_in(page, manager.username, demo.password)
    detail = reverse("documents:detail", args=[document.pk])

    def verify_panel(heading):
        assert page.goto(detail).status == 200
        panel = page.get_by_role("region", name=re.compile("^" + heading))
        approval = panel.locator("dd").filter(has_text=signer.get_full_name())
        expect(approval).to_be_visible()
        for width in (390, 1280, 1366):
            page.set_viewport_size({"width": width, "height": 860})
            measure = approval.evaluate(
                """async (fact, surname) => {
                    await document.fonts.ready;
                    const text = document.createTreeWalker(fact, NodeFilter.SHOW_TEXT);
                    let node;
                    while ((node = text.nextNode())) {
                        const start = node.data.indexOf(surname);
                        if (start < 0) continue;
                        const range = document.createRange();
                        range.setStart(node, start);
                        range.setEnd(node, start + surname.length);
                        const bounds = fact.getBoundingClientRect();
                        return {
                            left: Math.max(0, bounds.left),
                            right: Math.min(document.documentElement.clientWidth, bounds.right),
                            lines: [...range.getClientRects()].map(r => [r.left, r.right]),
                        };
                    }
                    return null;
                }""",
                signer.last_name,
            )
            assert measure and len(measure["lines"]) > 1, (heading, width, measure)
            for left, right in measure["lines"]:
                assert measure["left"] - 1 <= left < right <= measure["right"] + 1, (
                    heading,
                    width,
                    measure,
                )

    verify_panel("Version on its way")
    document.refresh_from_db()
    services.schedule_version(
        actor=manager,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        effective_from=timezone.localdate(),
        reason="Release the approved document for use.",
    )
    verify_panel("Version in effect")
