"""Accessibility checks for ticket work, client organizations, and the portal."""

import pytest
from accessibility import Audit, page_routes
from django.urls import reverse
from helpers import field
from mail_dialogs import seed_mail_pages
from playwright.sync_api import expect

from accounts.models import User
from approvals.models import Attempt, State
from client_notices.models import Notice
from clients.models import Client
from desk.problem_reasons.models import ProblemReason
from desk.reply_templates.models import ReplyTemplate
from desk.tagging.models import TicketTag
from links.models import LinkAttachment
from request_forms.models import Catalog, RequestTemplate

pytestmark = pytest.mark.django_db(transaction=True)


def test_desk_and_portal_pages(page, view, demo, settings, monkeypatch):
    admin = User.objects.get(username="demo_admin")
    clinic = Client.objects.get(account_number="EXCLIN")
    pickup = RequestTemplate.objects.get(key="pickup")
    training = RequestTemplate.objects.get(key="example-training-account-change")
    training_step = training.approval_steps.get(key="review-training-access")
    training_ticket = Attempt.objects.get(
        slot__step=training_step, current__state=State.WAITING
    ).ticket
    client_ticket = Attempt.objects.get(
        slot__client_approval=True, current__state=State.WAITING
    ).ticket
    catalog = Catalog.objects.get(key="bottle-kits")
    link = LinkAttachment.objects.get(client=clinic, link__system__key="example-billing")
    reply = ReplyTemplate.objects.get(name="Confirm receipt")
    tag = TicketTag.objects.get(name="Delivery issue")
    problem_reason = ProblemReason.objects.get(name="Missing provider information")
    held = seed_mail_pages(settings, monkeypatch)

    audit = Audit(page, view)
    audit.sign_in(admin.username, demo.password)
    notice = Notice.objects.get()
    admin_routes = {
        "client_notices:detail": [notice.pk],
        "clients:client-detail": [clinic.pk],
        "pickups:site": [clinic.pk, clinic.sites.get(code="MAIN").pk],
        "clients:client-timeline": [clinic.pk],
        "link_records:link-detail": [link.link_id],
        "problem_reasons:detail": [problem_reason.pk],
        "reply_templates:detail": [reply.pk],
        "request_details:edit": [training_ticket.number],
        "request_forms:catalog-detail": [catalog.pk],
        "request_forms:catalog-edit": [catalog.pk],
        "request_forms:field-create": [pickup.pk],
        "request_forms:field-edit": [pickup.fields.get(key="container-count").pk],
        "request_forms:item-create": [catalog.pk],
        "request_forms:item-edit": [catalog.items.get(name="Cooler with ice packs").pk],
        "request_forms:template-copy": [pickup.pk],
        "request_forms:template-detail": [training.pk],
        "request_forms:template-edit": [pickup.pk],
        "request_forms:template-preview": [pickup.pk],
        "ticket_tags:detail": [tag.pk],
    }
    for route, args in admin_routes.items():
        audit.visit(route, reverse(route, args=args))

    for route in (
        "client_notices:list",
        "clients:client-list",
        "links:system-list",
        "problem_reasons:list",
        "reply_templates:list",
        "request_forms:catalog-create",
        "request_forms:catalog-list",
        "request_forms:preset-load",
        "request_forms:template-create",
        "request_forms:template-list",
        "ticket_mail:settings",
        "ticket_tags:list",
    ):
        audit.visit(route)

    audit.visit("approvals:setup-trial", reverse("approvals:setup-trial", args=[training.pk]))
    page.get_by_role("button", name="Try approvals", exact=True).click()
    expect(page.get_by_role("link", name=training_step.name, exact=True)).to_be_visible()
    audit.check("approvals:setup-trial")

    audit.visit(
        "desk:request-find",
        reverse("desk:request-find", query={"q": training_ticket.subject}),
    )
    expect(page.get_by_role("link", name=training_ticket.number, exact=True)).to_be_visible()
    audit.visit(
        "desk:request-list",
        reverse("desk:request-list", query={"view": "all", "q": training_ticket.number}),
    )
    if not view.phone:
        page.get_by_role("button", name="Display", exact=True).click()
        with page.expect_response("**/preferences/") as saved:
            page.get_by_role("button", name="Split view").click()
        assert saved.value.status == 204
        page.get_by_role("link", name=training_ticket.number, exact=True).press("Enter")
        pane = page.get_by_role("region", name="Ticket", exact=True)
        expect(pane.locator(".vr-page-title")).to_contain_text(training_ticket.number)
        audit.check("desk:request-list")

    audit.visit("desk:request-detail", reverse("desk:request-detail", args=[training_ticket.pk]))

    audit.sign_in("demo_supervisor", demo.password)
    for route in ("desk:reports", "desk:approval-reports", "link_records:person-search"):
        audit.visit(route)
    expect(field(page, "Patient, participant or donor key")).to_be_visible()
    for route in ("desk:request-access", "desk:request-history", "desk:request-export"):
        audit.visit(route, reverse(route, args=[training_ticket.pk]))
    audit.visit("ticket_mail:held")
    audit.visit("ticket_mail:review", reverse("ticket_mail:review", args=[held.pk]))

    audit.sign_in("demo_technical", demo.password)
    audit.visit("approvals:todo")
    expect(page.get_by_role("link", name=training_ticket.number, exact=True)).to_be_visible()
    audit.visit("ticket_tasks:mine")
    audit.visit("ticket_tasks:team", reverse("ticket_tasks:team", args=[training_ticket.team_id]))
    expect(page.get_by_role("link", name=training_ticket.number, exact=True)).to_be_visible()

    audit.sign_in("demo_client", demo.password)
    for route in (
        "portal:home",
        "portal:notices",
        "portal:instructions",
        "portal:request-list",
        "portal:request-create",
        "portal_forms:choose",
    ):
        audit.visit(route)
    audit.visit(
        "portal:request-detail", reverse("portal:request-detail", args=[client_ticket.number])
    )
    audit.visit("portal:notice", reverse("portal:notice", args=[notice.pk]))
    expect(page.get_by_role("button", name="Acknowledge notice")).to_be_visible()
    audit.visit("portal_forms:raise", reverse("portal_forms:raise", args=[pickup.key]))
    field(page, "Your reference").fill("ORD-TEST-000051")
    page.get_by_role("button", name="Send ticket", exact=True).click()
    expect(page.get_by_text("Check the highlighted fields below")).to_be_visible()
    audit.check("portal_forms:raise")

    audit.finish(page_routes("desk"))
