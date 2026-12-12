"""Download the applied ticket queue from the keyboard on desktop and phone."""

import csv
import secrets

import pytest
from django.urls import reverse
from helpers import contrast_failures, make_user, sign_in, theme_samples
from playwright.sync_api import expect

from core.models import AuditEvent
from desk import services
from taxonomy.models import RequestCategory

pytestmark = pytest.mark.django_db(transaction=True)


def test_download_filtered_queue(page, view):
    password = secrets.token_urlsafe(24)
    staff = make_user("queue_export", password, "technical")
    group = RequestCategory.objects.create(key="records", name="Records")
    category = RequestCategory.objects.create(key="copy", name="Copy", parent=group)
    for subject in ("Another request", "Copy requested"):
        ticket = services.create_request(
            actor=staff,
            category=category,
            channel="phone",
            subject=subject,
            first_entry_kind="note",
            first_entry_body="Call from the records office.",
        )
    sign_in(page, staff.username, password)
    page.goto(reverse("desk:request-list") + "?view=all&q=Copy")
    export = page.get_by_role("button", name="Export CSV", exact=True)
    expect(page.get_by_role("link", name=ticket.number, exact=True)).to_be_visible()
    expect(export).to_be_visible()
    expect(export).to_have_attribute("aria-describedby", "ticket-export-scope")
    for width in (360, 430) if view.phone else (1280,):
        page.set_viewport_size({"width": width, "height": 860})
        export.scroll_into_view_if_needed()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not contrast_failures(theme_samples(page))
    with page.expect_download() as download:
        export.press("Enter")
    with download.value.path().open(encoding="utf-8-sig") as file:
        assert [row["Number"] for row in csv.DictReader(file)] == [ticket.number]
    assert AuditEvent.objects.get(action="desk.tickets_exported").actor == staff
    assert not page.console_errors
