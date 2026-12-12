"""The recurrence watch after a CAPA closes, in the browser on the demonstration laboratory (whose
seed closes one CAPA with a 180-day watch and marks one later record as a possible recurrence): a
supervisor sets the watch period on the CAPA lists and a technical user reads it; the CAPA's owner
finds the waiting mark under Quality > Recurrences, records "Not a recurrence" from the CAPA's
Recurrence watch panel and finds the decision on the CAPA's and the nonconformance's pages; a staff
member who is neither owner nor supervisor has no Record decision button and is refused at the
address; and long unbroken area text fits a phone."""

# Named to sort late: CI splits the files into jobs by their
# position in name order (see test_workflow_capa_effectiveness_check.py).

import re

import pytest
from conftest import NARROW, Lab
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

NOTE = "Synthetic: same area, but a different cause."
LONG_AREA = "Z" * 80


def the_mark():
    from nonconformance.models import PossibleRecurrence

    mark = PossibleRecurrence.objects.select_related("nonconformance", "watch__capa").get()
    assert mark.decision == ""
    return mark


def form_of(page: Page, submit: str):
    """The form just opened by a link: the form dialog when the route is one, else the page. Visible
    is not ready: the dialog's form is inert until it has loaded."""
    expect(page.get_by_role("button", name=submit, exact=True)).to_be_visible()
    dialog = page.locator("#vr-form-dialog")
    if not dialog.is_visible():
        return page.locator("#main")
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    return dialog


def sideways(page: Page, where: str, problems: list):
    if page.viewport_size["width"] < 576:  # the phone checks also cover the 44px touch targets
        check(page, where, problems)
    elif page.evaluate("document.documentElement.scrollWidth > window.innerWidth"):
        problems.append(f"{where}: the page scrolls sideways")


def test_a_supervisor_sets_the_watch_period_and_a_technical_user_reads_it(
    page: Page, demo: Lab, view
):
    from nonconformance.models import CapaSettings

    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/quality/capas/")
    page.get_by_role("link", name="CAPA lists", exact=True).first.click()
    expect(page).to_have_url(re.compile(r"/capas/lists/$"))
    expect(page.get_by_role("heading", level=1)).to_be_visible()
    expect(
        page.locator("#watch-heading, legend").filter(has_text="Recurrence watch").first
    ).to_be_visible()
    days = field(page, "Recurrence watch (days)")
    expect(days).to_have_value("180")

    # Outside its limits is refused and what was typed stays.
    days.fill("0")
    page.locator("[name=reason]").fill("Apply the revised monitoring schedule.")
    page.get_by_role("button", name="Save").first.click()
    expect(page.locator("#main")).to_contain_text("Enter 1 to 730 days")
    expect(field(page, "Recurrence watch (days)")).to_have_value("0")

    field(page, "Recurrence watch (days)").fill("90")
    page.locator("[name=reason]").fill("Apply the revised monitoring schedule.")
    page.get_by_role("button", name="Save").first.click()
    expect(
        page.get_by_role("alert").or_(page.get_by_role("status")).filter(has_text="saved").first
    ).to_be_visible()
    assert CapaSettings.objects.get().recurrence_watch_days == 90
    expect(field(page, "Recurrence watch (days)")).to_have_value("90")
    problems = []
    sideways(page, f"CAPA lists, supervisor ({view.theme})", problems)

    page.context.clear_cookies()
    sign_in(page, "demo_technical", demo.password)
    page.goto("/quality/capas/lists/")
    panel = page.locator("section[aria-labelledby=watch-heading]")
    expect(panel).to_contain_text("For 90 days after a CAPA closes")
    expect(page.get_by_role("spinbutton")).to_have_count(0)
    expect(page.get_by_role("button", name="Save")).to_have_count(0)
    sideways(page, f"CAPA lists, technical ({view.theme})", problems)
    page.wait_for_load_state("networkidle")
    assert page.console_errors == []
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("entry", ["panel", "address"])
def test_the_owner_records_not_a_recurrence_and_finds_it_on_both_records(
    page: Page, demo: Lab, view, entry
):
    """`panel`: opened from the CAPA page's Recurrence watch panel, the way a person does, and
    saved back to that same page. `address`: opened at its own address, saved to the CAPA page."""
    from nonconformance.models import RecurrenceDecision

    mark = the_mark()
    capa, nc = mark.watch.capa, mark.nonconformance
    problems = []
    sign_in(page, "demo_technical", demo.password)
    assert capa.owner.username == "demo_technical"

    # The list: waiting for the owner, under Mine and All.
    page.goto("/quality/nonconformances/")
    page.get_by_role("link", name="Recurrences", exact=True).first.click()
    expect(page).to_have_url(re.compile(r"/recurrences/$"))
    row = page.locator("table tbody tr").filter(has_text=nc.number)
    expect(row).to_contain_text(capa.number)
    expect(row).to_contain_text("Specimen reception")
    expect(row).to_contain_text("Waiting")
    sideways(page, f"Recurrences ({view.theme})", problems)
    for show, expected in (("mine", 1), ("any", 1), ("decided", 0)):
        page.goto(f"/quality/recurrences/?show={show}")
        expect(page.locator("table tbody tr").filter(has_text=nc.number)).to_have_count(expected)
    page.goto("/quality/recurrences/?show=mine")
    expect(page.locator("table tbody tr").filter(has_text=nc.number)).to_have_count(1)

    # The NC's page offers the same decision.
    page.goto(f"/quality/nonconformances/{nc.pk}/")
    nc_panel = page.locator("section[aria-labelledby=recurrence-heading]")
    expect(nc_panel).to_contain_text(capa.number)
    expect(nc_panel.get_by_role("link", name=re.compile("Record decision"))).to_be_visible()
    sideways(page, f"Nonconformance, waiting ({view.theme})", problems)

    # The CAPA's panel: record the decision from it.
    page.goto(f"/quality/capas/{capa.pk}/")
    panel = page.locator("section[aria-labelledby=recurrence-heading]")
    panel.scroll_into_view_if_needed()
    expect(panel).to_contain_text("Watching")
    expect(panel).to_contain_text(nc.number)
    sideways(page, f"CAPA, waiting ({view.theme})", problems)
    if entry == "panel":
        panel.get_by_role("link", name=re.compile("Record decision")).click()
    else:
        page.goto(f"/quality/recurrences/{mark.pk}/decision/")
    dialog = form_of(page, "Record decision")
    expect(dialog).to_contain_text(nc.number)
    submit = dialog.get_by_role("button", name="Record decision", exact=True)
    sideways(page, f"Decision form ({view.theme})", problems)

    submit.click()  # a decision is required
    required = dialog.get_by_text("This field is required.")
    expect(required).to_have_count(2)  # the decision and the note
    mark.refresh_from_db()
    assert mark.decision == ""
    dialog.get_by_label("Not a recurrence", exact=True).check()
    submit.click()
    expect(required).to_have_count(1)  # the note is required too
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    expect(dialog.get_by_label("Not a recurrence", exact=True)).to_be_checked()
    field(dialog, "Note").fill(NOTE)
    submit.click()
    expect(page.get_by_text("Decision recorded.")).to_be_visible()
    expect(page.locator("#vr-form-dialog")).to_be_hidden()
    # Back on the CAPA's page itself: a fragment-only change would not reload it from the dialog.
    expect(page).to_have_url(re.compile(rf"/capas/{capa.pk}/$"))
    panel = page.locator("section[aria-labelledby=recurrence-heading]")
    expect(panel).to_contain_text("Not a recurrence")
    expect(panel).to_contain_text(NOTE)
    expect(panel.get_by_role("link", name=re.compile("Record decision"))).to_have_count(0)
    mark.refresh_from_db()
    assert mark.decision == RecurrenceDecision.NOT_RECURRENCE
    assert mark.decision_note == NOTE
    sideways(page, f"CAPA, decided ({view.theme})", problems)

    page.goto(f"/quality/nonconformances/{nc.pk}/")
    nc_panel = page.locator("section[aria-labelledby=recurrence-heading]")
    expect(nc_panel).to_contain_text("Not a recurrence")
    expect(nc_panel).to_contain_text(NOTE)
    expect(nc_panel.get_by_role("link", name=re.compile("Record decision"))).to_have_count(0)
    sideways(page, f"Nonconformance, decided ({view.theme})", problems)

    page.goto("/quality/recurrences/")
    expect(page.locator("table tbody tr").filter(has_text=nc.number)).to_have_count(0)
    page.goto("/quality/recurrences/?show=decided")
    expect(page.locator("table tbody tr").filter(has_text=nc.number)).to_contain_text(
        "Not a recurrence"
    )
    # Decided once: the address now refuses.
    page.goto(f"/quality/recurrences/{mark.pk}/decision/")
    expect(page.locator("#main")).to_contain_text("already recorded")
    page.wait_for_load_state("networkidle")
    assert not problems, "\n".join(problems)


def test_a_staff_member_who_is_not_the_owner_cannot_record_the_decision(page: Page, demo: Lab):
    mark = the_mark()
    capa, nc = mark.watch.capa, mark.nonconformance
    page.set_viewport_size(NARROW)
    sign_in(page, "demo_client_services", demo.password)
    assert capa.owner.username != "demo_client_services"
    page.goto("/quality/recurrences/?show=any")
    expect(page.locator("table tbody tr").filter(has_text=nc.number)).to_have_count(1)
    page.goto(f"/quality/capas/{capa.pk}/")
    panel = page.locator("section[aria-labelledby=recurrence-heading]")
    expect(panel).to_contain_text(nc.number)
    expect(page.get_by_role("link", name=re.compile("Record decision"))).to_have_count(0)
    page.goto(f"/quality/nonconformances/{nc.pk}/")
    expect(page.get_by_role("link", name=re.compile("Record decision"))).to_have_count(0)
    response = page.goto(f"/quality/recurrences/{mark.pk}/decision/")
    assert response.status == 403
    expect(page.get_by_role("heading", level=1)).to_have_text("You do not have access to this page")
    expect(page.get_by_role("button", name="Record decision", exact=True)).to_have_count(0)
    assert page.request.post(f"/quality/recurrences/{mark.pk}/decision/").status in (403, 400)
    mark.refresh_from_db()
    assert mark.decision == ""


def test_long_unbroken_area_text_fits_a_phone(page: Page, demo: Lab, view):
    mark = the_mark()
    capa, nc = mark.watch.capa, mark.nonconformance
    from django.db import connection

    from nonconformance.models import Nonconformance, PossibleRecurrence, RecurrenceWatch

    # What a watch and its marks record is guarded against change by database triggers, so the
    # synthetic long text is written with them off, in this test's own database.
    tables = [
        model._meta.db_table for model in (PossibleRecurrence, RecurrenceWatch, Nonconformance)
    ]
    with connection.cursor() as cursor:
        for table in tables:
            cursor.execute(f'ALTER TABLE "{table}" DISABLE TRIGGER USER')
        try:
            PossibleRecurrence.objects.filter(pk=mark.pk).update(area=LONG_AREA)
            Nonconformance.objects.filter(pk=nc.pk).update(area=LONG_AREA, title="Y" * 80)
            watch = RecurrenceWatch.objects.get(pk=mark.watch_id)
            watch.pairs = [{**pair, "area": LONG_AREA} for pair in watch.pairs]
            watch.save(update_fields=["pairs"])
        finally:
            for table in tables:
                cursor.execute(f'ALTER TABLE "{table}" ENABLE TRIGGER USER')

    problems = []
    sign_in(page, "demo_technical", demo.password)
    for where, url in (
        ("Recurrences", "/quality/recurrences/"),
        ("CAPA", f"/quality/capas/{capa.pk}/"),
        ("Nonconformance", f"/quality/nonconformances/{nc.pk}/"),
    ):
        if where == "Nonconformance":
            # The record's own heading is not part of this feature (an 80-character title
            # overflows it already): its panel is what is checked, under the usual title.
            Nonconformance.objects.filter(pk=nc.pk).update(title=nc.title)
        page.goto(url)
        expect(page.get_by_role("heading", level=1)).to_be_visible()
        expect(page.locator("#main")).to_contain_text(LONG_AREA[:20])
        sideways(page, f"{where} ({view.theme})", problems)
    # The decision form (opened at its address: a dialog over the page behind it).
    page.goto(f"/quality/recurrences/{mark.pk}/decision/")
    expect(form_of(page, "Record decision")).to_contain_text(LONG_AREA[:20])
    sideways(page, f"Decision form ({view.theme})", problems)
    page.wait_for_load_state("networkidle")
    assert not problems, "\n".join(problems)
