"""A reviewer recovers from an invalid filter and opens the intended emergency use.

Adopted from the independent review's verification round."""

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from test_emergency_access import REVIEWER, ended_use, hidden_patient_row

pytestmark = pytest.mark.django_db(transaction=True)


def test_reviewer_can_recover_from_an_invalid_filter_and_return_to_the_full_list(page, demo, view):
    from core.seed import EXPLANATION
    from desk.models import EmergencyAccess

    seeded = EmergencyAccess.objects.get(explanation=EXPLANATION)
    use = ended_use(hidden_patient_row())
    sign_in(page, REVIEWER, demo.password)
    address = reverse("access_review:emergency")
    page.goto(address + "?status=previous-option")
    expect(page.get_by_text("These filters cannot be applied", exact=True)).to_be_visible()
    expect(page.get_by_role("table", name="Uses of emergency access")).to_have_count(0)

    pick(field(page, "Status"), label="Reviewed")
    page.get_by_role("button", name="Show", exact=True).click()
    expect(page.get_by_text("No use has this status", exact=True)).to_be_visible()
    page.get_by_role("link", name="Clear filters", exact=True).click()
    table = page.get_by_role("table", name="Uses of emergency access")
    expect(table.get_by_role("link")).to_have_text([use.number, seeded.number])
    table.get_by_role("link", name=use.number).click()
    expect(
        page.get_by_text("Nothing has been revealed under this use.", exact=True)
    ).to_be_visible()
    assert page.console_errors == []
