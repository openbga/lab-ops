"""Exercise a saved label across the three carrier forms and measure the 120-character default."""

import re

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from test_nonconformance_links import record

from links.models import ExternalRecordLink, LinkAttachment
from links.services import add_link
from nonconformance.models import ExternalLink

pytestmark = pytest.mark.django_db(transaction=True)


def test_three_open_forms_can_retry_a_new_long_identifier_once_one_gives_it_a_label(page, demo):
    nc = record(2)
    known = ExternalLink.objects.get(nonconformance=nc)
    ticket = LinkAttachment.objects.get(link=known.link, request__isnull=False).request
    identifier = "ORD-" + "1234567890" * 11 + "1234567"
    assert len(identifier) == 121
    label = "Order reviewed on the evening shift"
    sign_in(page, nc.owner.username, demo.password)
    ticket_tab = page.context.new_page()
    org_tab = page.context.new_page()
    forms = (
        (page, reverse("nonconformance:record-link", args=[nc.pk]), "Link record"),
        (ticket_tab, reverse("link_records:request-link-add", args=[ticket.pk]), "Add link"),
        (org_tab, reverse("link_records:client-link-add", args=[ticket.client_id]), "Add link"),
    )
    for tab, url, submit in forms:
        tab.goto(url)
        pick(field(tab, "System"), label=known.link.system.name)
        pick(field(tab, "Record type"), label="Order")
        field(tab, "Identifier").fill(identifier)
        if tab == page:
            tab.get_by_label("Reviewed, affected", exact=True).check()
            field(tab, "Reason").fill("The investigation covered this order.")
        tab.get_by_role("button", name=submit, exact=True).click()
        expect(field(tab, "Label")).to_have_attribute("aria-invalid", "true")
        expect(field(tab, "Identifier")).to_have_value(identifier)
        expect(
            tab.get_by_text(re.compile("^Give a label of up to 120 characters:"))
        ).to_be_visible()
    assert not ExternalRecordLink.objects.filter(identifier=identifier).exists()

    field(org_tab, "Label").fill(label)
    org_tab.get_by_role("button", name="Add link", exact=True).click()
    expect(org_tab.locator("#links").get_by_role("link", name=label)).to_be_visible()
    for tab, _, submit in forms[:2]:
        expect(field(tab, "Label")).to_have_value("")
        tab.get_by_role("button", name=submit, exact=True).click()
        expect(tab.get_by_role("link", name=label, exact=True)).to_be_visible()
    shared = ExternalRecordLink.objects.get(identifier=identifier)
    assert shared.display_label == label
    assert LinkAttachment.objects.filter(link=shared, client_id=ticket.client_id).exists()
    assert LinkAttachment.objects.filter(link=shared, request=ticket).exists()
    assert ExternalLink.objects.filter(link=shared, nonconformance=nc, role="affected").exists()


@pytest.mark.xfail(
    strict=True,
    reason="Pre-existing at the base revision, not changed by this batch (follow-up recorded): an "
    "unbroken 120-character label widens the ticket, organization and portal link tables.",
)
@pytest.mark.parametrize("carrier", ["ticket", "organization", "portal"])
def test_implicit_label_at_120_characters_fits_the_reference_table(page, demo, carrier):
    nc = record(2)
    known = ExternalLink.objects.get(nonconformance=nc)
    ticket = LinkAttachment.objects.get(link=known.link, request__isnull=False).request
    identifier = "ORD" + "0123456789" * 11 + "0123456"
    assert len(identifier) == 120
    username = nc.owner.username
    selector = "#links .vr-table-wrap"
    if carrier == "organization":
        target = {"client_id": ticket.client_id}
        url = reverse("clients:client-detail", args=[ticket.client_id])
    else:
        target = {"request_id": ticket.pk, "expected_revision": ticket.revision}
        url = reverse("desk:request-detail", args=[ticket.pk])
        if carrier == "portal":
            target["shown_to_client"] = True
            username = "demo_client"
            url = reverse("portal:request-detail", args=[ticket.number])
            selector = 'section[aria-labelledby="references-heading"] .vr-table-wrap'
    sign_in(page, username, demo.password)
    page.goto(url)
    table = page.locator(selector)
    expect(table).to_be_visible()

    def overflow():
        result = {}
        for width in (390, 1280, 1366, 1440):
            page.set_viewport_size({"width": width, "height": 844})
            result[width] = table.evaluate("el => el.scrollWidth - el.clientWidth")
        return result

    before = overflow()
    attachment, created = add_link(
        actor=nc.owner,
        system=known.link.system,
        record_type="order",
        identifier=identifier,
        **target,
    )
    assert created and attachment.link.display_label == identifier
    page.reload()
    expect(table.get_by_role("rowheader").filter(has_text=identifier)).to_be_visible()
    after = overflow()
    assert all(extra <= max(before[width], 1) for width, extra in after.items()), (
        f"{carrier} reference table overflow before {before}, after {after}"
    )
