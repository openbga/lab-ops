"""Linked records and related nonconformances in the browser, on the demonstration laboratory: the
owner links an order record and removes it on a phone and a desktop, no person-level record
type is offered, nonconformances are linked in both directions and seen from both records, who is
offered the buttons, finding a record in the list by a linked identifier, and the forms opening
in the dialog."""

import re

import pytest
from conftest import DESKTOP, NARROW, Lab
from helpers import field, grid_search, pick, sign_in, wait_until_true
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

SIZES = [pytest.param(DESKTOP, id="desktop"), pytest.param(NARROW, id="phone")]


SEEDED = {1: "ACC-TEST-000301", 2: "ORD-TEST-000042", 3: "RPT-TEST-000210"}


def record(index):
    """One of the demonstration's records by the identifier it links (their numbers come from a
    sequence that a test database does not restart): 1 the refrigerator record the technician
    owns, 2 and 3 the related pair client services owns (3 closed)."""
    from nonconformance.models import ExternalLink

    return ExternalLink.objects.get(link__identifier=SEEDED[index]).nonconformance


def open_record(page: Page, nc):
    page.goto(f"/quality/nonconformances/{nc.pk}/")
    expect(page.locator("#records-heading")).to_be_visible()


def records_rows(page: Page):
    return page.locator("table[aria-labelledby=records-heading] tbody tr")


def related_rows(page: Page):
    return page.locator("table[aria-labelledby=related-heading] tbody tr")


def history(page: Page):
    return page.locator("#history-heading").locator(
        "xpath=ancestor::*[self::section or self::div][1]"
    )


def open_dialog(page: Page, name: str):
    page.get_by_role("link", name=name, exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    return dialog


def sign_in_fresh(page: Page, username: str, demo: Lab):
    page.wait_for_load_state("networkidle")
    page.context.clear_cookies()  # the account menu is in the drawer on a phone
    sign_in(page, username, demo.password)


def fill_record_form(dialog, identifier, *, role):
    pick(field(dialog, "System"), index=1)
    pick(field(dialog, "Record type"), label="Order")
    field(dialog, "Identifier").fill(identifier)
    dialog.get_by_label(role, exact=True).check()


@pytest.mark.parametrize("size", SIZES)
def test_the_owner_links_an_order_record_and_removes_it(page: Page, demo: Lab, size):
    page.set_viewport_size(size)
    nc = record(1)
    sign_in(page, "demo_technical", demo.password)
    open_record(page, nc)
    expect(page.get_by_role("link", name="Link a record", exact=True)).to_have_count(1)
    dialog = open_dialog(page, "Link a record")
    submit = dialog.get_by_role("button", name="Link record", exact=True)
    submit.click()
    expect(dialog).to_contain_text("required")
    fill_record_form(dialog, "ORD-TEST-000777", role="Corrected or replacement")
    dialog.locator("[name=reason]").fill("Identify the replacement order.")
    field(dialog, "Label").fill("Synthetic replacement order")
    submit.click()
    expect(page.get_by_text("Record linked.")).to_be_visible()
    row = records_rows(page).filter(has_text="ORD-TEST-000777")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("Synthetic replacement order")
    expect(row).to_contain_text("Order")
    expect(row).to_contain_text("Corrected or replacement")
    expect(row).to_contain_text(re.compile(r"\d{4}-\d{2}-\d{2} by"))
    expect(row.get_by_role("link", name="Synthetic replacement order", exact=True)).to_have_count(1)
    expect(page.get_by_text("Record linked", exact=True).first).to_be_visible()
    if size == NARROW:
        problems = []
        check(page, "record page with a linked record", problems)
        assert not problems, "\n".join(problems)

    row.get_by_role("link", name=re.compile("^Remove")).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    remove = dialog.get_by_role("button", name="Remove record", exact=True)
    remove.click()
    expect(dialog).to_contain_text("required")
    field(dialog, "Reason").fill("Synthetic: linked to the wrong record.")
    remove.click()
    expect(page.get_by_text("Linked record removed.")).to_be_visible()
    expect(records_rows(page).filter(has_text="ORD-TEST-000777")).to_have_count(0)
    expect(page.get_by_text("Linked record removed", exact=True).first).to_be_visible()
    expect(page.get_by_text("Synthetic: linked to the wrong record.")).to_be_visible()
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_no_person_level_record_type_is_offered(page: Page, demo: Lab):
    nc = record(1)
    sign_in(page, "demo_technical", demo.password)
    open_record(page, nc)
    dialog = open_dialog(page, "Link a record")
    options = dialog.locator("select[name=record_type] option")
    expect(options.filter(has_text="Order")).to_have_count(1)  # the form has loaded in the dialog
    labels = [text.strip() for text in options.all_text_contents()]
    assert "Order" in labels
    assert not [t for t in labels if re.search("patient|participant|donor", t, re.I)], labels
    assert dialog.locator("option[value=patient]").count() == 0
    expect(dialog).to_contain_text(
        "Patients, research participants and donors cannot be linked here."
    )


def test_the_owner_links_nonconformances_in_both_directions(page: Page, demo: Lab):
    first, second, third = record(1), record(2), record(3)
    sign_in(page, "demo_technical", demo.password)
    open_record(page, first)

    # The wrong direction (the other has a higher number) is refused and keeps the input.
    dialog = open_dialog(page, "Link a nonconformance")
    field(dialog, "Nonconformance number").fill(second.number)
    dialog.get_by_label("This nonconformance is a recurrence of it", exact=True).check()
    dialog.locator("[name=reason]").fill("The investigation found a common cause.")
    dialog.get_by_role("button", name="Link nonconformance", exact=True).click()
    expect(dialog).to_contain_text("has a higher number than this nonconformance")
    expect(field(dialog, "Nonconformance number")).to_have_value(second.number)
    expect(
        dialog.get_by_label("This nonconformance is a recurrence of it", exact=True)
    ).to_be_checked()
    assert related_rows(page).filter(has_text=second.number).count() == 0

    # The valid direction is saved.
    dialog.get_by_label("It is a recurrence of this nonconformance", exact=True).check()
    dialog.locator("[name=reason]").fill("The investigation found a common cause.")
    dialog.get_by_role("button", name="Link nonconformance", exact=True).click()
    expect(page.get_by_text("Nonconformance linked.")).to_be_visible()
    row = related_rows(page).filter(has_text=second.number)
    expect(row).to_have_count(1)
    expect(row).to_contain_text(second.title)
    expect(row).to_contain_text("A recurrence of this one")

    # A plain relation to the closed record.
    dialog = open_dialog(page, "Link a nonconformance")
    field(dialog, "Nonconformance number").fill(third.number.lower())
    dialog.get_by_label("Related", exact=True).check()
    dialog.locator("[name=reason]").fill("The investigation found a common cause.")
    dialog.get_by_role("button", name="Link nonconformance", exact=True).click()
    expect(page.get_by_text("Nonconformance linked.")).to_be_visible()
    row = related_rows(page).filter(has_text=third.number)
    expect(row).to_have_count(1)
    expect(row).to_contain_text("Related")
    assert third.status == "closed"

    # The other record shows the link from its side, and its owner removes it from there.
    sign_in_fresh(page, "demo_client_services", demo)
    open_record(page, second)
    row = related_rows(page).filter(has_text=first.number)
    expect(row).to_have_count(1)
    expect(row).to_contain_text("This is a recurrence of it")
    row.get_by_role("link", name=re.compile("^Remove")).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    field(dialog, "Reason").fill("Synthetic: not the same problem.")
    dialog.get_by_role("button", name=re.compile("^Remove")).click()
    expect(page.get_by_text("Linked nonconformance removed.")).to_be_visible()
    expect(related_rows(page).filter(has_text=first.number)).to_have_count(0)
    expect(page.get_by_text("Linked nonconformance removed", exact=True).first).to_be_visible()
    # The first record's page no longer lists the second.
    open_record(page, first)
    expect(related_rows(page).filter(has_text=second.number)).to_have_count(0)
    expect(related_rows(page).filter(has_text=third.number)).to_have_count(1)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_a_recurrence_of_an_earlier_record_is_saved_from_the_later_one(page: Page, demo: Lab):
    first, second = record(1), record(2)
    sign_in(page, "demo_client_services", demo.password)
    open_record(page, second)
    dialog = open_dialog(page, "Link a nonconformance")
    field(dialog, "Nonconformance number").fill(first.number)
    dialog.get_by_label("This nonconformance is a recurrence of it", exact=True).check()
    dialog.locator("[name=reason]").fill("The investigation found a common cause.")
    dialog.get_by_role("button", name="Link nonconformance", exact=True).click()
    expect(page.get_by_text("Nonconformance linked.")).to_be_visible()
    row = related_rows(page).filter(has_text=first.number)
    expect(row).to_contain_text("This is a recurrence of it")
    sign_in_fresh(page, "demo_supervisor", demo)
    open_record(page, first)
    expect(related_rows(page).filter(has_text=second.number)).to_contain_text(
        "A recurrence of this one"
    )
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []


def test_who_is_offered_the_link_buttons(page: Page, demo: Lab):
    second, third = record(2), record(3)
    assert second.owner.username == "demo_client_services"
    sign_in(page, "demo_technical", demo.password)
    open_record(page, second)
    expect(page.locator("#related-heading")).to_be_visible()
    expect(records_rows(page).filter(has_text="ORD-TEST-000042")).to_have_count(1)
    expect(related_rows(page).filter(has_text=third.number)).to_have_count(1)
    expect(page.get_by_role("link", name="Link a record", exact=True)).to_have_count(0)
    expect(page.get_by_role("link", name="Link a nonconformance", exact=True)).to_have_count(0)
    expect(records_rows(page).get_by_role("link", name=re.compile("^Remove"))).to_have_count(0)
    expect(related_rows(page).get_by_role("link", name=re.compile("^Remove"))).to_have_count(0)
    # The addresses are refused too.
    assert page.goto(f"/quality/nonconformances/{second.pk}/records/new/").status in (403, 404)

    # The owner and a supervisor are offered them.
    for username in ("demo_client_services", "demo_supervisor"):
        sign_in_fresh(page, username, demo)
        open_record(page, second)
        expect(page.get_by_role("link", name="Link a record", exact=True)).to_have_count(1)
        expect(page.get_by_role("link", name="Link a nonconformance", exact=True)).to_have_count(1)
        expect(records_rows(page).get_by_role("link", name=re.compile("^Remove"))).to_have_count(1)


def test_the_list_search_finds_a_record_by_a_linked_identifier(page: Page, demo: Lab):
    first, second = record(1), record(2)
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/quality/nonconformances/")
    search = grid_search(page, re.compile("^Filter"))
    search.fill("ord-test-000042")
    search.press("Enter")
    expect(page).to_have_url(re.compile("q=ord-test-000042"))
    expect(page.get_by_role("link", name=re.compile(second.number)).first).to_be_visible()
    expect(page.get_by_role("link", name=re.compile(first.number))).to_have_count(0)
    # Only an exact identifier matches.
    page.goto("/quality/nonconformances/?q=ord-test-0000")
    expect(page.get_by_role("link", name=re.compile(second.number))).to_have_count(0)
    page.wait_for_load_state("networkidle")


def test_the_forms_open_in_the_dialog_and_return_focus(page: Page, demo: Lab):
    nc = record(1)
    sign_in(page, "demo_technical", demo.password)
    open_record(page, nc)
    for name in ("Link a record", "Link a nonconformance"):
        button = page.get_by_role("link", name=name, exact=True)
        button.click()
        dialog = page.locator("#vr-form-dialog")
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role("heading", name=re.compile(name))).to_have_count(1)
        # The focus is inside the dialog, and Escape-free Cancel gives it back to the button.
        wait_until_true(
            page, "document.querySelector('#vr-form-dialog').contains(document.activeElement)"
        )
        dialog.get_by_role("link", name="Cancel", exact=True).click()
        expect(dialog).to_be_hidden()
        expect(button).to_be_focused()
        expect(page).to_have_url(re.compile(rf"/quality/nonconformances/{nc.pk}/$"))
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
