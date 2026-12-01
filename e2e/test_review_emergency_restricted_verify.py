"""Verify the reviewer's status filter, page boundary and recovery in each supported layout."""

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from test_emergency_restricted import AGENT, REVIEWER, ended_use, restricted_ticket

pytestmark = pytest.mark.django_db(transaction=True)


def past_uses(ticket):
    from accounts.models import User
    from desk.models import EmergencyAccess, EmergencyKind

    account = User.objects.get(username=AGENT)
    now = timezone.now()
    return EmergencyAccess.objects.bulk_create(
        [
            EmergencyAccess(
                user=account,
                user_name=account.username,
                user_username=account.username,
                user_roles="Client services",
                ticket=ticket,
                kind=EmergencyKind.RESTRICTED_TICKET,
                reason="other",
                explanation="Synthetic queue history.",
                started_at=now - timedelta(hours=hours + 1),
                ends_at=now - timedelta(hours=hours),
            )
            for hours in range(54, 3, -1)
        ]
    )


@pytest.mark.parametrize("script", [True, False], ids=["script", "no-script"])
def test_reviewer_filters_and_starts_a_fresh_reading(browser, demo, live_server, view, script):
    ticket = restricted_ticket()
    oldest, *_, newest = past_uses(ticket)
    path = reverse("access_review:emergency")
    with browser.new_context(
        base_url=live_server.url,
        viewport=view.viewport,
        color_scheme=view.theme,
        java_script_enabled=script,
    ) as session:
        tab = session.new_page()
        sign_in(tab, REVIEWER, demo.password)
        tab.goto(path + "?status=unknown")
        expect(tab.get_by_text("These filters cannot be applied")).to_be_visible()
        expect(tab.get_by_role("link", name=newest.number, exact=True)).to_have_count(0)
        tab.get_by_role("link", name="Clear filters", exact=True).click()
        expect(tab.get_by_role("link", name=newest.number, exact=True)).to_be_visible()

        tab.goto(path + "?status=waiting")
        next_link = tab.get_by_role("link", name="Next page")
        query = parse_qs(urlsplit(next_link.get_attribute("href")).query)
        assert query == {"status": ["waiting"], "page": ["2"], "upto": [str(newest.pk)]}
        later = ended_use(ticket)
        next_link.click()
        expect(tab.get_by_role("link", name=oldest.number, exact=True)).to_be_visible()
        expect(tab.get_by_role("link", name=later.number, exact=True)).to_have_count(0)
        # Adapted (coordinator): the tab keeps its own inline status form, which works without
        # script at every width, instead of the shared toolbar's Filter and sort sheet (needs
        # script on a phone: verification finding M1). A new choice starts a fresh reading.
        form = tab.locator("form.vr-filter-form")
        if script:
            pick(field(form, "Status"), label="Any status")
        else:
            form.locator("select[name=status]").select_option("")
        form.get_by_role("button", name="Show").click()
        expect(tab.get_by_role("link", name=later.number, exact=True)).to_be_visible()
        if script:
            pick(field(form, "Status"), label="Waiting for review")
        else:
            form.locator("select[name=status]").select_option("waiting")
        form.get_by_role("button", name="Show").click()
        assert parse_qs(urlsplit(tab.url).query) == {"status": ["waiting"]}
        expect(tab.get_by_role("link", name=later.number, exact=True)).to_be_visible()


@pytest.mark.xfail(
    strict=True,
    reason="Predates this change, in the shared layout: without script the System theme starts "
    "light (templates/layouts/document.html, static/js/theme-init.js). Kept as a known limit.",
)
@pytest.mark.parametrize("width", [390, 1366])
def test_review_tab_follows_the_system_dark_preference_without_script(
    browser, demo, live_server, width
):
    with browser.new_context(
        base_url=live_server.url,
        viewport={"width": width, "height": 844},
        color_scheme="dark",
        java_script_enabled=False,
    ) as session:
        tab = session.new_page()
        sign_in(tab, REVIEWER, demo.password)
        tab.goto(reverse("access_review:emergency"))
        expect(tab.get_by_role("heading", level=1)).to_contain_text("emergency access")
        assert tab.locator("html").get_attribute("data-bs-theme") == "dark"
