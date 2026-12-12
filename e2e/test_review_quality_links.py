"""Independent operator journeys for linked records and related nonconformances."""

import re

import pytest
from conftest import DESKTOP, NARROW
from helpers import field, grid_search, native_select, pick, sign_in, wait_until_true
from playwright.sync_api import expect
from test_kept_typing_nonconformance import STAFF, open_in_dialog, signed_out_by_inactivity
from test_nonconformance_links import open_record, record, records_rows, related_rows
from test_phone_layout import check

from nonconformance import services
from nonconformance.models import ExternalLink

pytestmark = pytest.mark.django_db(transaction=True)


def fits(page, view, surface):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), surface
    if view.phone:
        problems = []
        check(page, surface, problems)
        assert not problems, "\n".join(problems)


def test_four_actions_from_the_record_and_their_direct_urls(page, demo, view):
    nc, other = record(2), record(3)
    sign_in(page, "demo_client_services", demo.password)
    open_record(page, nc)
    row = records_rows(page)
    pair = related_rows(page)
    expect(row).to_contain_text("ORD-TEST-000042")
    expect(pair).to_contain_text(other.number)
    fits(page, view, "Record with both panels populated")
    for trigger, title, submit, field_name in (
        (
            page.get_by_role("link", name="Link a record", exact=True),
            "Link a record",
            "Link record",
            "Identifier",
        ),
        (
            row.get_by_role("link", name=re.compile("^Remove")),
            "Remove linked record",
            "Remove record",
            "Reason",
        ),
        (
            page.get_by_role("link", name="Link a nonconformance", exact=True),
            "Link a nonconformance",
            "Link nonconformance",
            "Nonconformance number",
        ),
        (
            pair.get_by_role("link", name=re.compile("^Remove")),
            "Remove linked nonconformance",
            "Remove link",
            "Reason",
        ),
    ):
        url = trigger.get_attribute("href")
        trigger.click()
        dialog = page.get_by_role("dialog").filter(
            has=page.get_by_role("button", name=submit, exact=True)
        )
        expect(dialog.get_by_role("heading", name=re.compile(title))).to_be_visible()
        expect(field(dialog, field_name)).to_be_visible()
        wait_until_true(
            page, "document.querySelector('#vr-form-dialog').contains(document.activeElement)"
        )
        if title == "Link a record":
            expect(dialog).to_contain_text(
                "Patients, research participants and donors cannot be linked here."
            )
            field(dialog, "Record type").click()
            menu = dialog.locator(".ts-dropdown:visible")
            expect(menu.get_by_role("option", name="Order", exact=True)).to_be_visible()
            expect(
                menu.get_by_role("option", name=re.compile("Patient|participant|Donor", re.I))
            ).to_have_count(0)
            page.keyboard.press("Escape")
        fits(page, view, f"{title} dialog")
        dialog.get_by_role("link", name="Cancel", exact=True).click()
        expect(trigger).to_be_focused()
        page.goto(url)
        expect(page.get_by_role("heading", level=1, name=re.compile(title))).to_be_visible()
        expect(field(page, field_name)).to_be_visible()
        expect(page.get_by_role("button", name=submit, exact=True)).to_be_visible()
        fits(page, view, f"{title} at its direct URL")
        page.get_by_role("link", name="Cancel", exact=True).click()
        expect(records_rows(page)).to_have_count(1)
        expect(related_rows(page)).to_have_count(1)
    assert not page.console_errors


def test_removals_empty_both_panels_update_search_and_keep_both_histories(page, demo, view):
    nc, other = record(2), record(3)
    sign_in(page, "demo_client_services", demo.password)
    page.goto("/quality/nonconformances/")
    if view.phone:
        page.get_by_role("button", name=re.compile("^Filter and sort")).click()
    search = grid_search(page, re.compile("^Filter"))
    search.fill("ord-test-000042")
    search.press("Enter")
    result = page.locator("table tbody").get_by_role("link", name=re.compile(nc.number))
    expect(result).to_be_visible()
    fits(page, view, "List with one identifier match")
    search_url = page.url
    result.click()
    row = records_rows(page)
    link_url = row.locator("th a").get_attribute("href")
    row.locator("th a").click()
    carrier = page.get_by_role("row").filter(
        has=page.get_by_role("link", name=nc.number, exact=True)
    )
    expect(carrier).to_contain_text("Current")
    expect(carrier).to_contain_text("Reviewed, not affected")
    fits(page, view, "Current carrier on link page")
    carrier.get_by_role("link", name=nc.number).click()
    for table, title, submit, reason in (
        (
            records_rows(page),
            "Remove linked record",
            "Remove record",
            "A different order was reviewed.",
        ),
        (
            related_rows(page),
            "Remove linked nonconformance",
            "Remove link",
            "The incidents had different causes.",
        ),
    ):
        table.get_by_role("link", name=re.compile("^Remove")).click()
        dialog = page.get_by_role("dialog").filter(
            has=page.get_by_role("heading", name=re.compile(title))
        )
        field(dialog, "Reason").fill(reason)
        dialog.get_by_role("button", name=submit, exact=True).click()
        expect(table).to_have_count(0)
        expect(page.get_by_text(reason, exact=True)).to_be_visible()
    for title in ("No linked records", "No related nonconformances"):
        expect(page.get_by_text(title, exact=True)).to_be_visible()
    fits(page, view, "Record with both panels empty")
    open_record(page, other)
    expect(related_rows(page)).to_have_count(0)
    expect(page.get_by_text("The incidents had different causes.", exact=True)).to_be_visible()
    page.goto(link_url)
    expect(carrier).to_contain_text("Removed")
    expect(carrier).to_contain_text("A different order was reviewed.")
    fits(page, view, "Removed carrier on link page")
    page.goto(search_url)
    expect(page.get_by_text("No nonconformances match", exact=True)).to_be_visible()
    assert not page.console_errors


@pytest.mark.browser_context_args(java_script_enabled=False)
@pytest.mark.parametrize("size", [DESKTOP, NARROW], ids=["desktop", "phone"])
def test_all_four_forms_submit_with_javascript_disabled(page, demo, size):
    page.set_viewport_size(size)
    nc, other = record(1), record(2)
    sign_in(page, "demo_technical", demo.password)
    open_record(page, nc)
    page.get_by_role("link", name="Link a record", exact=True).click()
    page.locator("select[name=system]").select_option(index=1)
    page.locator("select[name=record_type]").select_option("order")
    field(page, "Identifier").fill("ORD-REVIEW-82")
    page.get_by_label("Involved", exact=True).check()
    page.locator("[name=reason]").fill("This record supports the investigation.")
    page.get_by_role("button", name="Link record", exact=True).click()
    row = records_rows(page).filter(has_text="ORD-REVIEW-82")
    expect(row).to_be_visible()
    row.get_by_role("link", name=re.compile("^Remove")).click()
    field(page, "Reason").fill("The review covered a different order.")
    page.get_by_role("button", name="Remove record", exact=True).click()
    expect(row).to_have_count(0)
    page.get_by_role("link", name="Link a nonconformance", exact=True).click()
    field(page, "Nonconformance number").fill(other.number)
    page.get_by_label("Related", exact=True).check()
    page.locator("[name=reason]").fill("The investigation found a common cause.")
    page.get_by_role("button", name="Link nonconformance", exact=True).click()
    related = related_rows(page).filter(has_text=other.number)
    expect(related).to_be_visible()
    related.get_by_role("link", name=re.compile("^Remove")).click()
    field(page, "Reason").fill("The investigations covered different incidents.")
    page.get_by_role("button", name="Remove link", exact=True).click()
    expect(related).to_have_count(0)
    expect(
        page.get_by_text("The investigations covered different incidents.", exact=True)
    ).to_be_visible()


@pytest.mark.parametrize("surface", ["linked-identifier", "removal-reason"])
def test_linked_record_tables_fit_their_card(page, demo, surface):
    nc = record(1)
    seeded = ExternalLink.objects.get(nonconformance=nc)
    sign_in(page, "demo_technical", demo.password)
    if surface == "linked-identifier":
        identifier = "REVIEW" + "0123456789" * 19
        services.link_record(
            reason="Include the record reviewed.",
            actor=nc.owner,
            nc=nc,
            expected_revision=nc.revision,
            system=seeded.link.system,
            record_type="order",
            identifier=identifier,
            display_label="Review order",
            role="reviewed",
        )
        open_record(page, nc)
        row = records_rows(page).filter(has_text="Review order")
        expect(row).to_contain_text(identifier)
    else:
        reason = (
            "The evening shift reviewed the courier manifest and the collection log. "
            "The order belonged to the morning delivery, so the team removed it from this "
            "investigation and recorded the correct order separately."
        )
        services.unlink_record(
            actor=nc.owner,
            nc=nc,
            expected_revision=nc.revision,
            external_link=seeded,
            reason=reason,
        )
        page.goto(f"/links/{seeded.link_id}/")
        row = page.get_by_role("row").filter(
            has=page.get_by_role("link", name=nc.number, exact=True)
        )
        expect(row).to_contain_text(reason)
    card = row.locator("xpath=ancestor::table/parent::*")
    overflow = {}
    for width in (390, 1280, 1366, 1440):
        page.set_viewport_size({"width": width, "height": 844})
        extra = card.evaluate("el => el.scrollWidth - el.clientWidth")
        if extra > 1:
            overflow[width] = extra
    assert not overflow, f"{surface} card overflow (CSS pixels): {overflow}"


def test_timed_out_link_dialog_returns_the_selected_system_type_and_role(page, demo):
    nc = record(2)
    system = ExternalLink.objects.get(nonconformance=nc).link.system
    dialog = open_in_dialog(page, demo, "Link a record", "Link a record")
    pick(field(dialog, "System"), label=system.name)
    pick(field(dialog, "Record type"), label="Order")
    field(dialog, "Identifier").fill("ORD-REVIEW-73")
    field(dialog, "Identifier scheme").fill("placer order")
    field(dialog, "Label").fill("Replacement order")
    dialog.get_by_label("Corrected or replacement", exact=True).check()
    signed_out_by_inactivity(page)
    sign_in(page, STAFF, demo.password, visit=False)
    expect(page).to_have_url(re.compile(rf"/{nc.pk}/records/new/$"))
    expect(native_select(field(page, "System"))).to_have_value(str(system.pk))
    expect(native_select(field(page, "Record type"))).to_have_value("order")
    expect(field(page, "Identifier")).to_have_value("ORD-REVIEW-73")
    expect(field(page, "Identifier scheme")).to_have_value("placer order")
    expect(field(page, "Label")).to_have_value("Replacement order")
    expect(page.get_by_label("Corrected or replacement", exact=True)).to_be_checked()
    page.locator("[name=reason]").fill("This record supports the investigation.")
    page.get_by_role("button", name="Link record", exact=True).click()
    row = records_rows(page).filter(has_text="ORD-REVIEW-73")
    expect(row).to_contain_text("Replacement order")
    expect(row).to_contain_text("Corrected or replacement")
