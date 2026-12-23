"""Staff can compare a nonconformance's revisions and make both copies."""

import csv
import re
import secrets

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

from core import preferences
from core.models import AuditEvent, LabModule, UserPreference
from nonconformance import services
from nonconformance.models import Severity, Source

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def revised_record(page: Page):
    password = secrets.token_urlsafe(24)
    actor = make_user("quality_history", password, "supervisor")
    LabModule.objects.create(key="nonconformance", is_enabled=True, revision=1)
    long_code = "SyntheticEquipmentLabel" * 12
    record = services.raise_nonconformance(
        actor=actor,
        title="Rinse unit label",
        description=f"Receiving label {long_code}",
        source=Source.INTERNAL,
        severity=Severity.MINOR,
        area="–",
        owner=actor,
    )
    record = services.update_details(
        actor=actor,
        nc=record,
        expected_revision=record.revision,
        title="Rinse bench label",
        description=record.description,
        source=record.source,
        severity=record.severity,
        reason="The intake entry named the wrong work area.",
    )
    sign_in(page, actor.username, password)
    return record


def test_history_comparison_and_exports(page: Page, view: View, revised_record):
    record = revised_record
    page.goto(reverse("nonconformance:detail", args=[record.pk]))
    page.get_by_role("link", name="Record history", exact=True).click()
    expect(page.get_by_role("heading", name="Record history", exact=True)).to_be_visible()
    pick(field(page, "Earlier revision"), label="Revision 1")
    page.get_by_role("button", name="Compare", exact=True).click()
    comparison = page.get_by_role("region", name="Revision comparison")
    title = comparison.get_by_role("row").filter(has=page.get_by_role("rowheader", name="Title"))
    expect(title).to_contain_text("Rinse unit label")
    expect(title).to_contain_text("Rinse bench label")
    expect(comparison.get_by_text(record.description, exact=False)).to_have_count(2)
    area = comparison.get_by_role("row").filter(has_text="Area or section")
    expect(area.get_by_role("cell").nth(0)).to_contain_text("Entered dash")
    expect(area.get_by_role("cell").nth(1)).to_have_accessible_name(re.compile("Empty field$"))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    page.get_by_role("button", name="Help", exact=True).first.click()
    help_drawer = page.get_by_role("dialog", name="Page documentation")
    expect(help_drawer.get_by_text("Compare two revisions", exact=True)).to_be_visible()
    help_drawer.get_by_role("button", name="Close documentation").click()

    with page.expect_download() as pending:
        page.get_by_role("button", name="Download CSV", exact=True).click()
    with pending.value.path().open(encoding="utf-8-sig") as file:
        rows = list(csv.DictReader(file))
    assert any(
        row["Row type"] == "Field change" and row["New value"] == "Rinse bench label"
        for row in rows
    )
    assert any(
        row["Field"] == "Area or section"
        and row["Previous value"] == "–"
        and row["New value"] == ""
        for row in rows
    )

    page.get_by_role("button", name="Printable history", exact=True).click()
    expect(page.get_by_role("heading", name=record.number, exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Current values", exact=True)).to_be_visible()
    expect(
        page.get_by_text("The intake entry named the wrong work area.", exact=False)
    ).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    exports = AuditEvent.objects.filter(action="record_history.exported", object_id=str(record.pk))
    assert {event.after["format"] for event in exports} == {"csv", "html"}
    assert not page.console_errors


@pytest.mark.parametrize("language", ["ar", "ur"])
def test_history_time_order_on_right_to_left_pages(page: Page, revised_record, settings, language):
    settings.TIME_ZONE = "Asia/Kathmandu"
    UserPreference.objects.create(
        user=revised_record.owner, key=preferences.LANGUAGE_KEY, value=language
    )
    url = reverse("record_history:detail", args=["nc", revised_record.pk])
    page.goto(f"{url}?earlier=1&later=2")
    expect(page.locator("html")).to_have_attribute("dir", "rtl")
    comparison = page.get_by_role("region", name="Revision comparison")
    raised = comparison.locator("time").first
    heading = page.locator(".vr-timeline-head time").first
    # Text content alone cannot detect a plus sign displayed after the zone digits.
    for width in (1280, 390):
        page.set_viewport_size({"width": width, "height": 850})
        for stamp in (raised, heading):
            expect(stamp).to_be_visible()
            expect(stamp).to_contain_text("+0545")
            positions = stamp.evaluate(
                """el => {
                    const range = document.createRange();
                    const text = el.firstChild;
                    const positions = [];
                    for (let i = 0; i < text.length; i++) {
                        if (text.data[i] === " ") continue;
                        range.setStart(text, i);
                        range.setEnd(text, i + 1);
                        const rect = range.getBoundingClientRect();
                        positions.push([rect.top, rect.left]);
                    }
                    return positions;
                }"""
            )
            assert positions and positions == sorted(positions)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
