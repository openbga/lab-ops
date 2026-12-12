import re

import pytest
from django.urls import reverse
from helpers import sign_in
from playwright.sync_api import expect

from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory

pytestmark = pytest.mark.django_db(transaction=True)


def test_laboratory_setup_opens_its_filtered_lists(page, demo, view):
    sign_in(page, "demo_admin", demo.password)
    page.get_by_role("link", name="Laboratory setup", exact=True).click()
    main = page.get_by_role("main")
    expect(main).to_contain_text("No run recorded")
    expect(main).to_contain_text("Email notices needing attention")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("link", name="See jobs and email notices").click()
    expect(page.get_by_role("heading", name="Email notices", exact=True)).to_be_visible()
    page.go_back()
    main.locator('[data-row="teams-without-active-members"]').click()
    expect(page.get_by_role("link", name="Example intake cover", exact=True)).to_be_visible()
    page.go_back()
    main.locator('[data-row="categories-without-target"]').click()
    expect(
        page.get_by_text("No active categories without a service target", exact=True)
    ).to_be_visible()
    page.go_back()
    main.locator('[data-row="certificates-ending"]').click()
    filtered_list = f"{reverse('locations:certificates')}?certificates=ending"
    expect(page).to_have_url(re.compile(re.escape(filtered_list) + r"$"))
    table = main.get_by_role("table", name="Laboratory certificates")
    authority = "Example Federal Program"
    issuer = page.get_by_text(authority, exact=True)
    row = table.get_by_role("row").filter(has=issuer)
    expect(row).to_be_visible()
    expect(row.get_by_text("EX-0000000000", exact=True)).to_be_visible()
    excluded_issuer = table.get_by_text("Example Accreditation Body", exact=True)
    expect(excluded_issuer).to_have_count(0)

    laboratory = PerformingLaboratory.objects.get(pk=INITIAL_LABORATORY_ID)
    profile = f"{reverse('lab-profile', args=[laboratory.pk])}#certificates-heading"
    laboratory_link = row.get_by_role("link", name=laboratory.name, exact=True)
    expect(laboratory_link).to_have_attribute("href", profile)
    laboratory_link.click()
    expect(page).to_have_url(re.compile(re.escape(profile) + r"$"))
    expect(main.get_by_role("heading", level=1)).to_have_text(laboratory.name)
    profile_certificates = main.get_by_role("table", name="Certificates", exact=True)
    expect(profile_certificates.get_by_role("link", name=authority, exact=True)).to_be_visible()


def test_records_review_opens_its_filtered_lists(page, demo, view):
    sign_in(page, "demo_supervisor", demo.password)
    page.get_by_role("link", name="Records review", exact=True).click()
    main = page.get_by_role("main")
    expect(main).to_contain_text("Next review due")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("link", name="See audit reviews and interval").click()
    expect(page.get_by_role("heading", name="Where reviews stand")).to_be_visible()
    page.go_back()
    main.locator('[data-row="emergency-uses-waiting"]').click()
    expect(main.get_by_role("link", name="EA-", exact=False).first).to_be_visible()
    page.go_back()
    main.locator('[data-row="unused-accounts"]').click()
    expect(main.get_by_text("former_technician", exact=True)).to_be_visible()
