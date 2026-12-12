"""A supervisor records a notice as evidence and opens an outstanding recipient's ticket."""

import re
import secrets

import pytest
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect

from client_notices.models import FollowUp
from client_notices.selectors import today
from client_notices.tests.factories import post_notice
from clients.models import Client, ClientSite, PortalAccess
from core.models import LabModule
from nonconformance import services
from taxonomy.models import RequestCategory

pytestmark = pytest.mark.django_db(transaction=True)


def fits(page, dialog, view):
    for width in [360, 430] if view.phone else [1280]:
        page.set_viewport_size({"width": width, "height": view.viewport["height"]})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert dialog.evaluate("d => d.scrollWidth <= d.clientWidth + 1")
    page.set_viewport_size(view.viewport)


def test_notice_evidence_and_follow_up(page, view, settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
    password = secrets.token_urlsafe(24)
    manager = make_user("desk_lead", password, "supervisor")
    organization = Client.objects.create(name="Pine Office")
    member = make_user("office_account", password, client=organization)
    site = ClientSite.objects.create(name="East", client=organization)
    PortalAccess.objects.create(user=member, client=organization, whole_organization=True)
    notice = post_notice(manager, site=site)
    category = RequestCategory.objects.create(
        key="opening-times",
        name="Opening times",
        parent=RequestCategory.objects.create(key="service-group", name="Service"),
    )
    LabModule.objects.create(key="nonconformance", is_enabled=True, revision=1)
    record = services.raise_nonconformance(
        actor=manager,
        title="Office hours",
        description="Outdated schedule.",
        source="internal",
        severity="minor",
    )
    services.record_impact(
        actor=manager,
        nc=record,
        expected_revision=record.revision,
        impact="not_applicable",
        impact_assessment="Reviewed the office schedule.",
        client_notice="told",
        client_told_on=today(),
        client_told_by=manager,
        client_told_how="By phone.",
        reason="Record the call.",
    )
    sign_in(page, manager.username, password)
    page.goto(reverse("nonconformance:detail", args=[record.pk]))
    page.get_by_role("link", name="Record impact").click()
    dialog = page.locator("#vr-form-dialog")
    evidence = field(dialog, "Client notice number")
    evidence.fill("CN-INVALID")
    field(dialog, "Reason").fill("Keep the reference.")
    dialog.get_by_role("button", name="Save impact").click()
    expect(evidence).to_be_focused()
    expect(evidence).to_have_value("CN-INVALID")
    fits(page, dialog, view)
    evidence.fill(notice.number)
    dialog.get_by_role("button", name="Save impact").click()
    expect(dialog).to_be_hidden()
    page.get_by_role("link", name=notice.number, exact=True).click()
    trigger = page.get_by_role("link", name=re.compile("^New follow-up ticket"))
    trigger.press("Enter")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="Close form")).to_be_enabled()
    fits(page, dialog, view)
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()
    trigger.press("Enter")
    pick(field(dialog, "Category"), str(category.pk))
    dialog.get_by_role("button", name="Create ticket").click()
    expect(page.get_by_role("main")).to_contain_text("Client notice follow-up")
    ticket = FollowUp.objects.get().ticket
    assert ticket.site == site
    page.goto(reverse("client_notices:detail", args=[notice.pk]))
    expect(page.get_by_role("link", name=ticket.number)).to_be_visible()
    expect(trigger).to_have_count(0)
    assert page.console_errors == []
