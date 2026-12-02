"""Verification of the visible form hints and card layout at the supported input boundaries."""

import re

import pytest
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from test_nonconformance_links import open_dialog, open_record, record, records_rows

from links import services as ticket_links
from links.models import LinkAttachment
from nonconformance import services
from nonconformance.models import ExternalLink

pytestmark = pytest.mark.django_db(transaction=True)

# One source identifier at the documented 200-character limit.
LONG_ID = "ORD-" + "0123456789" * 19 + "012345"


def assert_fits(page, element):
    overflow = {}
    for width in (390, 1280, 1366, 1440):
        page.set_viewport_size({"width": width, "height": 844})
        extra = element.evaluate("el => el.scrollWidth - el.clientWidth")
        if extra > 1:
            overflow[width] = extra
    assert not overflow, f"horizontal overflow by viewport width (CSS pixels): {overflow}"


def test_blank_label_hint_describes_the_label_that_is_saved(page, demo):
    nc = record(1)
    sign_in(page, "demo_technical", demo.password)
    open_record(page, nc)
    dialog = open_dialog(page, "Link a record")
    pick(field(dialog, "System"), index=1)
    pick(field(dialog, "Record type"), label="Order")
    field(dialog, "Identifier").fill(LONG_ID)
    dialog.get_by_label("Involved", exact=True).check()
    label = field(dialog, "Label")
    expect(label).to_have_value("")
    hint = label.evaluate(
        """el => el.getAttribute('aria-describedby').split(/\\s+/)
            .map(id => document.getElementById(id).textContent).join(' ')"""
    )
    dialog.get_by_role("button", name="Link record", exact=True).click()
    linked = records_rows(page).filter(has_text=LONG_ID)
    expect(linked.locator("th a")).to_have_text(LONG_ID[:119] + "…")
    assert re.search("120|119|shorten|truncat|ellipsis", hint, re.I), hint


@pytest.mark.parametrize("surface", ["record-table", "link-page", "remove-dialog"])
def test_a_new_order_with_its_default_long_label_fits(page, demo, surface):
    nc = record(1)
    system = ExternalLink.objects.get(nonconformance=nc).link.system
    row = services.link_record(
        actor=nc.owner,
        nc=nc,
        expected_revision=nc.revision,
        system=system,
        record_type="order",
        identifier=LONG_ID,
        role="reviewed",
    )
    sign_in(page, "demo_technical", demo.password)
    open_record(page, nc)
    linked = records_rows(page).filter(has_text=LONG_ID)
    expect(linked.locator("th a")).to_have_text(LONG_ID[:119] + "…")
    if surface == "record-table":
        assert_fits(page, linked.locator("xpath=ancestor::table/parent::*"))
    elif surface == "link-page":
        linked.locator("th a").click()
        expect(page).to_have_url(re.compile(rf"/links/{row.link_id}/$"))
        expect(page.get_by_role("heading", level=1)).to_contain_text(row.link.display_label)
        assert_fits(page, page.locator("html"))
    else:
        linked.get_by_role("link", name=re.compile("^Remove")).click()
        dialog = page.get_by_role("dialog")
        expect(dialog.get_by_text(row.link.display_label, exact=True)).to_be_visible()
        assert_fits(page, dialog.locator(".modal-body"))


@pytest.mark.parametrize("carrier", ["nonconformance", "ticket"])
def test_removed_carrier_row_fits_a_reason_naming_a_source_identifier(page, demo, carrier):
    nc = record(2)
    quality = ExternalLink.objects.get(nonconformance=nc)
    reason = f"Superseded by order {LONG_ID}."
    if carrier == "nonconformance":
        services.unlink_record(
            actor=nc.owner,
            nc=nc,
            expected_revision=nc.revision,
            external_link=quality,
            reason=reason,
        )
        number = nc.number
    else:
        attached = LinkAttachment.objects.get(link=quality.link, request__isnull=False)
        ticket_links.remove_link(
            actor=nc.owner,
            attachment_id=attached.pk,
            reason=reason,
            expected_revision=attached.request.revision,
        )
        number = attached.request.number
    sign_in(page, nc.owner.username, demo.password)
    page.goto(f"/links/{quality.link_id}/")
    row = page.get_by_role("row").filter(has=page.get_by_role("link", name=number, exact=True))
    expect(row).to_contain_text("Removed")
    expect(row).to_contain_text(reason)
    assert_fits(page, row.locator("xpath=ancestor::table/parent::*"))


def test_both_wrong_directions_explain_number_order_in_the_dialog(page, demo):
    lower, higher = record(1), record(2)
    sign_in(page, "demo_supervisor", demo.password)
    for nc, other, choice, comparison in (
        (lower, higher, "This nonconformance is a recurrence of it", "higher"),
        (higher, lower, "It is a recurrence of this nonconformance", "lower"),
    ):
        open_record(page, nc)
        dialog = open_dialog(page, "Link a nonconformance")
        field(dialog, "Nonconformance number").fill(other.number)
        dialog.get_by_label(choice, exact=True).check()
        dialog.get_by_role("button", name="Link nonconformance", exact=True).click()
        expect(dialog).to_contain_text(f"{other.number} has a {comparison} number")
        expect(dialog).to_contain_text("the recurrence is the one with the higher number")
        expect(field(dialog, "Nonconformance number")).to_have_value(other.number)
