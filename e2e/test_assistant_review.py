"""Review synthetic assistant activity and open a patient disclosure count."""

import csv
import re
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import sign_in
from playwright.sync_api import expect

from accounts.models import User
from assistants.models import Activity, Connection, Disclosure
from core.models import AccessKind, AccessRecord
from desk.portal_scope import portal_requests

pytestmark = pytest.mark.django_db(transaction=True)


def test_review_assistant_activity(page, demo, view):
    reviewer = User.objects.get(username="demo_supervisor")
    ticket = portal_requests(User.objects.get(username="demo_client")).first()
    connection = Connection.objects.create(
        user=reviewer,
        client_id="synthetic-reader",
        client_name="Example reader",
        redirect_uri="https://reader.invalid/unused",
        resource="https://lab.invalid/mcp",
        expires_at=timezone.now() + timedelta(days=1),
    )
    Activity.objects.create(
        account=reviewer,
        actor=reviewer,
        connection=connection,
        client_name=connection.client_name,
        action=Activity.Action.CALL,
        outcome=Activity.Outcome.ALLOWED,
        operation="patient_value",
        object_type=ticket._meta.label_lower,
        object_id=str(ticket.pk),
        classes=[Disclosure.PATIENT],
        request_ref="a" * 32,
    )
    AccessRecord.objects.create(
        account=reviewer,
        capacity="laboratory",
        ticket_id=ticket.pk,
        kind=AccessKind.PERSON_KEY,
        object_type="links.linkattachment",
        object_id="1",
        assistant_connection_id=connection.pk,
        request_ref="a" * 32,
    )
    sign_in(page, reviewer.username, demo.password)
    tabs = page.get_by_role("navigation", name="Audit review lists")
    for width in (360, 430) if view.phone else (1280, 1366):
        page.set_viewport_size({"width": width, "height": 860})
        page.goto(reverse("audit_review:changes"))
        tabs.get_by_role("link", name="Assistants", exact=True).press("Enter")
        rows = page.get_by_role("table", name="Audit review: assistants").locator("tbody tr")
        expect(rows).to_have_count(1)
        for text in (connection.client_name, ticket.number, "One patient value", "Allowed"):
            expect(rows).to_contain_text(text)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.get_by_role("button", name="Help", exact=True).press("Enter")
        drawer = page.get_by_role("dialog", name="Page documentation")
        expect(drawer).to_contain_text("assistant activity")
        drawer.get_by_role("button", name="Close documentation").press("Enter")

    with page.expect_download() as download:
        page.get_by_role("link", name="Export CSV").click()
    with download.value.path().open(encoding="utf-8-sig") as data:
        [row] = csv.DictReader(data)
        assert row["Assistant"] == connection.client_name
        assert row["Information"] == "One patient value"
    tabs.get_by_role("link", name="People").click()
    page.get_by_role(
        "link", name=re.compile(r"^1 patient information sent to assistants by ")
    ).click()
    records = page.get_by_role("table", name="Audit review: access records").locator("tbody tr")
    expect(records).to_have_count(1)
    expect(records).to_contain_text(connection.client_name)
    expect(records).to_contain_text("Sent a person-level key to an assistant")
    page.goto(reverse("desk:request-access", args=[ticket.pk]))
    expect(page.get_by_role("table")).to_contain_text(connection.client_name)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert not page.console_errors
