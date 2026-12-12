"""Confirm the linked-record changes through the quality, organization and ticket pages."""

import re

import pytest
from django.urls import reverse
from helpers import sign_in
from playwright.sync_api import expect
from test_nonconformance_links import open_record, record, records_rows
from test_review_quality_links_verify import LONG_ID

from links.models import LinkAttachment
from links.services import add_link
from nonconformance import services
from nonconformance.models import ExternalLink

pytestmark = pytest.mark.django_db(transaction=True)


def test_quality_removal_shows_the_full_identifier_and_the_selected_scheme(page, demo, view):
    """Adapted (coordinator, confirmation round): the two orders share a typed label (no label is
    generated); the confirmation tells them apart by identifier and scheme."""
    nc = record(1)
    system = ExternalLink.objects.get(nonconformance=nc).link.system
    schemes = ("Placer order", "Filler order")
    for scheme in schemes:
        services.link_record(
            reason="Include the record reviewed.",
            actor=nc.owner,
            nc=nc,
            expected_revision=nc.revision,
            system=system,
            record_type="order",
            identifier=LONG_ID,
            identifier_scheme=scheme,
            display_label="Sibling order",
            role="reviewed",
        )
        nc.refresh_from_db()
    sign_in(page, nc.owner.username, demo.password)
    open_record(page, nc)
    rows = records_rows(page).filter(has_text=LONG_ID)
    expect(rows).to_have_count(2)
    for scheme in schemes:
        row = rows.filter(has_text=scheme)
        link = row.get_by_role("link", name=re.compile("^Remove"))
        link.click()
        dialog = page.get_by_role("dialog")
        identifier_fact = (
            dialog.locator("dt")
            .filter(has_text=re.compile("^Identifier$"))
            .locator("xpath=following-sibling::dd[1]")
        )
        expect(identifier_fact).to_have_text(f"{LONG_ID} {scheme}")
        expect(identifier_fact).to_be_visible()
        assert dialog.locator(".modal-body").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        dialog.get_by_role("link", name="Cancel", exact=True).click()
        expect(link).to_be_focused()


@pytest.mark.parametrize("carrier", ["ticket", "organization", "portal"])
def test_no_generated_label_reaches_the_other_carriers_links_table(page, demo, carrier):
    """Adapted (coordinator, confirmation round): no label is generated any more. A new link with
    a 200-character identifier and no label is refused on every carrier, so these tables keep
    their width."""
    from django.core.exceptions import ValidationError

    nc = record(2)
    reference = ExternalLink.objects.get(nonconformance=nc)
    ticket = LinkAttachment.objects.get(link=reference.link, request__isnull=False).request
    username = nc.owner.username
    selector = "#links .vr-table-wrap"
    if carrier in ("ticket", "portal"):
        kwargs = {"request_id": ticket.pk, "expected_revision": ticket.revision}
        address = reverse("desk:request-detail", args=[ticket.pk])
        if carrier == "portal":
            kwargs["shown_to_client"] = True
            username = "demo_client"
            address = reverse("portal:request-detail", args=[ticket.number])
            selector = 'section[aria-labelledby="references-heading"] .vr-table-wrap'
    else:
        kwargs = {"client_id": ticket.client_id}
        address = reverse("clients:client-detail", args=[ticket.client_id])
    sign_in(page, username, demo.password)
    page.goto(address)
    frame = page.locator(selector)
    expect(frame).to_be_visible()

    def measure():
        offsets = {}
        for width in (390, 1280, 1366, 1440):
            page.set_viewport_size({"width": width, "height": 844})
            offsets[width] = frame.evaluate("el => el.scrollWidth - el.clientWidth")
        return offsets

    baseline = measure()
    with pytest.raises(ValidationError) as refused:
        add_link(
            actor=nc.owner,
            system=reference.link.system,
            record_type="order",
            identifier=LONG_ID,
            **kwargs,
        )
    assert refused.value.message_dict["display_label"] == [
        "Give a label of up to 120 characters: the identifier is longer than a label holds."
    ]
    page.reload()
    expect(frame).to_be_visible()
    assert measure() == baseline
