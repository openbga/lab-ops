"""Exercise ticket location access, filters, corrections and transfers on the staff desk."""

import secrets

import pytest
from django.urls import reverse
from helpers import field, make_user, menu_item, pick, sign_in
from playwright.sync_api import expect
from test_ticket_workspace import toggle

pytestmark = pytest.mark.django_db(transaction=True)


def test_correction_and_laboratory_transfer(page, sign_in_as, view):
    from desk.models import ServiceRequest
    from locations.models import PerformingLaboratory, Region, RegionCountry
    from teams.models import Team

    sign_in_as("supervisor")
    region = Region.objects.create(name="North")
    RegionCountry.objects.create(region=region, country="CA")
    lab = PerformingLaboratory.objects.create(code="NOR", name="Example North")
    target = Team.objects.create(name="North team", slug="north-team", laboratory=lab)
    ticket = ServiceRequest.objects.filter(status="open", country="").first()
    page.goto(reverse("desk:request-detail", args=[ticket.pk]))
    dialog = page.locator("#vr-form-dialog")
    menu_item(page, "More", "Correct country").click()
    expect(dialog).to_be_visible()
    pick(field(dialog, "Country"), "CA")
    dialog.get_by_role("button", name="Correct country").click()
    expect(field(dialog, "Reason")).to_be_focused()
    expect(field(dialog, "Country")).to_contain_text("Canada")
    field(dialog, "Reason").fill("Confirmed destination")
    dialog.get_by_role("button", name="Correct country").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("main .vr-facts").first).to_contain_text("Canada")
    page.get_by_role("link", name="Assign", exact=True).first.click()
    pick(field(dialog, "Assign to"), f"{target.pk}:")
    field(dialog, "Reason").fill("Equipment available")
    dialog.get_by_role("button", name="Assign", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.locator(".vr-entries").first).to_contain_text("Example North")
    ticket.refresh_from_db()
    assert ticket.region == region and ticket.laboratory == lab
    page.goto(
        reverse(
            "desk:request-list", query={"view": "all", "group_by": "region", "laboratory": lab.pk}
        )
    )
    table = page.locator('table[data-vr-grid="desk.requests"]')
    expect(table).to_contain_text("Example North")
    expect(table.get_by_role("link", name=ticket.number)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("button", name="Help", exact=True).click()
    drawer = page.get_by_role("dialog", name="Page documentation")
    expect(drawer).to_contain_text("Group by")
    expect(drawer).to_contain_text("Performing laboratory")
    drawer.get_by_role("button", name="Close documentation").click()
    assert not page.console_errors


def test_filter_tickets_across_regions_and_laboratories(page, view):
    from desk.services import create_request
    from locations.models import PerformingLaboratory, Region, RegionCountry
    from region_access.models import RegionGrant, RegionPolicy
    from taxonomy.models import RequestCategory
    from teams.models import Team, TeamMembership

    password = secrets.token_urlsafe(18)
    reader = make_user("location-reader", password, "technical")
    supervisor = make_user("location-supervisor", password, "supervisor")
    west = "Western Coastal and Inland Districts"
    spruce = "Example Spruce Environmental Chemistry and Microbiology Reference Laboratory"
    for country, name in (("CA", "North"), ("NZ", "South"), ("IE", west)):
        region = Region.objects.create(name=name)
        RegionCountry.objects.create(region=region, country=country)
        if country != "IE":
            RegionGrant.objects.create(user=reader, granted_by=supervisor, region=region)
    group = RequestCategory.objects.create(key="location-work", name="Location work")
    tickets = {}
    for lab, countries in (
        ("Cedar", ("CA", "IE")),
        ("Spruce", ("IE", "GB")),
        ("Harbor", ("CA", "NZ", "IE")),
    ):
        laboratory = PerformingLaboratory.objects.create(
            code=lab.upper(), name=spruce if lab == "Spruce" else f"Example {lab}"
        )
        team = Team.objects.create(name=f"{lab} intake", slug=lab.lower(), laboratory=laboratory)
        if lab != "Harbor":
            TeamMembership.objects.create(user=reader, team=team)
        category = RequestCategory.objects.create(
            key=lab.lower(), name=f"{lab} work", parent=group, default_team=team
        )
        for country in countries:
            ticket = create_request(
                actor=supervisor,
                category=category,
                country=country,
                channel="phone",
                subject=f"{lab} pickup from {country}",
                first_entry_kind="note",
                first_entry_body="Confirm the pickup time.",
            )
            tickets[country, lab] = ticket.number
    RegionPolicy.objects.create(is_enabled=True)

    sign_in(page, reader.username, password)
    page.goto(reverse("desk:request-list", query={"view": "all"}))
    numbers = page.locator("#ticket-list .vr-row-link")
    expect(numbers).to_have_count(6)
    assert set(numbers.all_text_contents()) == set(tickets.values()) - {tickets["IE", "Harbor"]}

    expect(page.locator(".vr-ticket-location:visible")).to_have_count(0)
    if view.phone:
        page.get_by_role("button", name="Filter and sort", exact=True).press("Enter")
        expect(page.get_by_role("dialog", name="Filter and sort")).to_be_focused()
    else:
        page.set_viewport_size({**view.viewport, "width": 1200})
        toggle(page)
        compact = page.get_by_role("region", name="Ticket list")
        expect(compact.locator(".vr-ticket-location:visible")).to_have_count(6)
        for country, lab, lab_name, region in (
            ("IE", "Spruce", spruce, west),
            ("GB", "Spruce", spruce, "No region"),
            ("CA", "Harbor", "Example Harbor", "North"),
        ):
            row = compact.get_by_role("row").filter(
                has=page.get_by_role("link", name=tickets[country, lab], exact=True)
            )
            location = row.locator(".vr-ticket-location")
            expect(location.get_by_text(lab_name, exact=True)).to_be_visible()
            expect(location.get_by_text(region, exact=True)).to_be_visible()
        assert compact.evaluate(
            """el => el.scrollWidth <= el.clientWidth
                && Array.from(el.querySelectorAll('.vr-table-wrap'))
                    .every(wrap => wrap.scrollWidth <= wrap.clientWidth + 1)"""
        )
        compact.get_by_role("button", name="Filter and sort", exact=True).press("Enter")
    toolbar = page.get_by_role("search", name="Filter tickets")
    toolbar.get_by_role("button", name="More filters").press("Enter")
    filters = toolbar.locator(".vr-grid-more.show")
    expect(filters).to_be_visible()
    rows = filters.locator(":scope > .vr-field")
    region_filter = rows.nth(0).get_by_role("combobox", name="Region", exact=True)
    laboratory_filter = rows.nth(1).get_by_role(
        "combobox", name="Performing laboratory", exact=True
    )
    grouping = rows.nth(2).get_by_role("combobox", name="Group by", exact=True)
    pick(region_filter, label="North")
    pick(laboratory_filter, label="Example Cedar")
    pick(grouping, label="Performing laboratory")
    if view.phone:
        width_ratio = laboratory_filter.evaluate(
            "el => el.closest('.ts-control').getBoundingClientRect().width / "
            "el.closest('.vr-grid-more').getBoundingClientRect().width"
        )
        assert width_ratio >= 0.9
    toolbar.get_by_role("button", name="Apply", exact=True).press("Enter")
    expect(numbers).to_have_text([tickets["CA", "Cedar"]])
    expect(page.locator("#ticket-list .vr-ticket-group")).to_have_text("Example Cedar")
    if not view.phone:
        location = page.locator("#ticket-list .vr-ticket-location")
        expect(location.get_by_text("Example Cedar", exact=True)).to_be_visible()
        expect(location.get_by_text("North", exact=True)).to_be_visible()
    assert not page.console_errors
