"""Opening a restricted ticket with emergency access, in the browser: staff holding "Can use
emergency access" who cannot read a restricted ticket find it by its number, are offered the way to
open it (the form in the shared form dialog), are refused it empty, start it with a reason and an
explanation and land on the ticket read-only with the banner, at both widths in both themes; a
reviewer opens the use on Access review's Emergency access tab once it has ended and records a
review; a staff account without the capability is offered nothing and gets Not found at the
address. Synthetic demonstration data only."""

import re
from datetime import timedelta

import pytest
from conftest import View
from django.urls import reverse
from django.utils import timezone
from helpers import field, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

AGENT = "demo_client_services"  # holds the capability, cannot read restricted tickets
REVIEWER = "demo_supervisor"  # reads everything and holds the review capability
WITHOUT = "demo_technical"  # holds neither
EXPLANATION = "Synthetic: the team is out and a caller needs the status of this request."
REVIEW_NOTE = "Synthetic: asked the shift lead, the reason held."


def no_sideways_scroll(page: Page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), (
        "the page scrolls sideways"
    )


def restricted_ticket(username: str = AGENT):
    """A restricted ticket outside privacy that the account cannot ordinarily open."""
    from accounts.models import User
    from desk.models import ServiceRequest
    from desk.selectors import staff_requests

    readable = staff_requests(User.objects.get(username=username))
    ticket = (
        ServiceRequest.objects.filter(category__is_restricted=True)
        .exclude(category__preset="privacy")
        .exclude(pk__in=readable.values("pk"))
        .select_related("team")
        .first()
    )
    assert ticket is not None, "the demo seed holds a restricted ticket the person cannot read"
    return ticket


def ended_use(ticket):
    """A use by the agent opening the ticket whose end has passed, with one record of the ticket
    being opened under it (rows cannot be updated)."""
    from accounts.models import User
    from core.models import AccessCapacity, AccessKind, AccessRecord
    from desk.models import EmergencyAccess

    agent = User.objects.get(username=AGENT)
    now = timezone.now()
    use = EmergencyAccess.objects.create(
        user=agent,
        user_name=agent.get_full_name() or agent.username,
        user_username=agent.username,
        user_roles="Client services",
        ticket=ticket,
        kind="restricted_ticket",
        reason="critical_result",
        explanation="Synthetic: an emergency that has ended.",
        started_at=now - timedelta(minutes=65),
        ends_at=now - timedelta(minutes=5),
    )
    AccessRecord.objects.create(
        account=agent,
        capacity=AccessCapacity.LABORATORY,
        kind=AccessKind.TICKET,
        ticket_id=ticket.pk,
        emergency_use_id=use.pk,
    )
    return use


# The main journey in every view; each view costs a seeded database.
def test_open_a_restricted_ticket_with_emergency_access(page: Page, demo, view: View):
    from desk.models import EmergencyAccess

    ticket = restricted_ticket()
    number = ticket.number
    original_uses = list(EmergencyAccess.objects.values_list("pk", flat=True))
    new_uses = EmergencyAccess.objects.exclude(pk__in=original_uses)
    sign_in(page, AGENT, demo.password)
    page.goto(f"{reverse('desk:request-find')}?q={number}")
    notice = page.get_by_text(re.compile(rf"{number} is in a restricted category, so it is not"))
    expect(notice).to_be_visible()
    expect(page.get_by_text(ticket.subject)).to_have_count(0)
    no_sideways_scroll(page)

    page.get_by_role("link", name="Use emergency access", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(page.get_by_role("dialog", name=f"Emergency access: {number}")).to_be_visible()
    start = dialog.get_by_role("button", name="Open with emergency access", exact=True)
    expect(start).to_be_visible()
    expect(dialog.get_by_text(ticket.subject)).to_have_count(0)
    no_sideways_scroll(page)

    start.click()
    expect(dialog.get_by_text("Choose why you need it.").first).to_be_visible()
    expect(
        dialog.get_by_text("Say why you need it, without patient information.").first
    ).to_be_visible()
    assert not new_uses.exists()
    no_sideways_scroll(page)

    reason = dialog.get_by_label("Reporting a critical or urgent result")
    reason.check()
    expect(reason).to_be_checked()
    field(dialog, "What the emergency is").fill(EXPLANATION)
    password = field(dialog, "Your password")
    if password.count():
        password.fill(demo.password)
    start.click()

    detail = reverse("desk:request-detail", args=[ticket.pk])
    expect(page).to_have_url(re.compile(re.escape(detail)))
    expect(
        page.get_by_text(
            re.compile(r"You opened this restricted ticket with emergency access until \d\d:\d\d")
        )
    ).to_be_visible()
    expect(page.get_by_role("heading", level=1)).to_contain_text(number)
    use = new_uses.get()
    assert use.kind == "restricted_ticket" and use.explanation == EXPLANATION
    for name in ("Assign", "Status", "Add entry"):
        expect(
            page.get_by_role("link", name=re.compile(rf"^{name}")).or_(
                page.get_by_role("button", name=re.compile(rf"^{name}"))
            )
        ).to_have_count(0)
    expect(page.get_by_text("Reply or add a note")).to_have_count(0)
    no_sideways_scroll(page)
    assert page.console_errors == []


def test_the_start_page_works_as_a_full_page_without_script(browser, demo, live_server):
    ticket = restricted_ticket()
    context = browser.new_context(base_url=live_server.url, java_script_enabled=False)
    page = context.new_page()
    try:
        sign_in(page, AGENT, demo.password)
        page.goto(reverse("desk:request-emergency-open", args=[ticket.pk]))
        expect(page.get_by_role("heading", level=1)).to_contain_text(ticket.number)
        expect(page.get_by_label("Reporting a critical or urgent result")).to_be_visible()
        expect(page.get_by_role("link", name="Cancel")).to_be_visible()
        no_sideways_scroll(page)
    finally:
        context.close()


def test_staff_without_the_capability_are_offered_and_given_nothing(page: Page, demo):
    ticket = restricted_ticket(WITHOUT)
    sign_in(page, WITHOUT, demo.password)
    page.goto(f"{reverse('desk:request-find')}?q={ticket.number}")
    expect(page.get_by_role("heading", level=1)).to_be_visible()
    expect(page.get_by_text("is in a restricted category")).to_have_count(0)
    expect(page.get_by_role("link", name="Use emergency access")).to_have_count(0)
    response = page.goto(reverse("desk:request-emergency-open", args=[ticket.pk]))
    assert response.status == 404


def test_a_reviewer_reviews_an_ended_use(page: Page, demo):
    ticket = restricted_ticket()
    use = ended_use(ticket)
    sign_in(page, REVIEWER, demo.password)
    page.goto(reverse("access_review:emergency"))
    expect(page.get_by_text("Opening the restricted ticket").first).to_be_visible()
    no_sideways_scroll(page)
    page.get_by_role("link", name=re.compile(re.escape(use.number))).first.click()
    expect(page).to_have_url(re.compile(rf"/access-review/emergency/{use.pk}/$"))
    expect(page.get_by_text("Opened during the use").first).to_be_visible()
    expect(page.get_by_text("Opened the ticket").first).to_be_visible()
    no_sideways_scroll(page)

    page.get_by_label("Appropriate", exact=True).check()
    field(page, "What you checked and found").fill(REVIEW_NOTE)
    page.get_by_role("button", name="Record review", exact=True).click()
    expect(page.get_by_text(REVIEW_NOTE)).to_be_visible()
    expect(page.get_by_role("button", name="Record review")).to_have_count(0)
    no_sideways_scroll(page)
    assert page.console_errors == []
