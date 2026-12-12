"""The service desk's main journeys (docs/workflows.md 1 to 6), at a desktop and a phone width in
both themes: log a ticket from a call, log the contact, reply and wait on the client, assign it,
resolve and close it from the list; and a complaint reviewed by a second supervisor."""

import re

import pytest
from conftest import DESKTOP, NARROW, View
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def open_dialog_action(page: Page, view: View, name: str):
    """A ticket page action (Assign, Status): a header button on a desktop; on a phone the same
    button sits in the page header above the content."""
    page.get_by_role("link", name=name, exact=True).first.click()
    return page.get_by_role("dialog")


def test_log_work_and_close_a_request(page: Page, demo, view: View):
    from desk.models import ServiceRequest, Status

    sign_in(page, "demo_client_services", demo.password)
    expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()
    expect(page.get_by_role("link", name=re.compile("^My open tickets"))).to_be_visible()

    # Journey 1: log a ticket from a call.
    page.goto("/requests/new/")
    pick(field(page, "Category"), index=1)
    expect(page.locator("#category-section")).to_contain_text("Goes to")
    # The category's ticket form may ask for details the caller does not have yet.
    not_known = page.get_by_label("Some required details are not known yet")
    if not_known.count():
        not_known.check()
    pick(field(page, "Organization"), label="Example Family Clinic")
    field(page, "Subject").fill("E2E result not received")
    field(page, "What the client asked").fill("Caller asks about order ORD-TEST-000099.")
    page.get_by_role("button", name="Log ticket").click()
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_contain_text("E2E result not received")
    created = ServiceRequest.objects.get(subject="E2E result not received")
    expect(heading).to_contain_text(created.number)

    add_entry = page.get_by_role("link", name="Add entry", exact=True)
    expect(add_entry).to_have_attribute("href", "#composer")
    if view.phone:
        box = add_entry.bounding_box()
        assert box["y"] > view.viewport["height"] * 0.75 and box["height"] >= 44
        add_entry.click()
        expect(page.locator("#composer")).to_be_in_viewport()

    # Journey 3: log the contact, then reply and wait on the client.
    composer = page.locator("#composer")
    composer.get_by_label("Log contact").check()
    expect(composer.get_by_text("Internal, not shown to the client")).to_be_visible()
    pick(field(composer, "Direction"), label="To the client")
    pick(field(composer, "By"), label="Phone")
    field(composer, "With whom").fill("Office manager")
    pick(field(composer, "Outcome"), label="Spoke with")
    field(composer, "Message").fill("Explained the result is pending a repeat.")
    composer.get_by_role("button", name="Send").click()
    expect(page.get_by_text("Contact logged.")).to_be_visible()
    expect(page.locator(".vr-entry-contact").first).to_contain_text("Spoke with")

    composer = page.locator("#composer")
    composer.get_by_label("Reply", exact=True).check()
    field(composer, "Message").fill("Please confirm the collection date.")
    pick(field(composer, "Then set status"), label="Waiting on client")
    composer.get_by_role("button", name="Send").click()
    expect(page.get_by_text("Reply sent.")).to_be_visible()
    expect(page.locator(".vr-page-meta")).to_contain_text("Waiting on client")

    # Journey 4: assign it to a person on the team.
    dialog = open_dialog_action(page, view, "Assign")
    pick(field(dialog, "Assign to"), label="Demo Client services (Client services)")
    dialog.get_by_role("button", name="Assign").click()
    expect(page.get_by_text("Assignment changed.")).to_be_visible()
    expect(page.locator(".vr-page-meta")).to_contain_text("Demo Client services")

    # Journey 5: resolve with a summary.
    dialog = open_dialog_action(page, view, "Status")
    dialog.get_by_label("Resolved").check()
    field(dialog, "Resolution summary").fill("Collection date confirmed; result released.")
    dialog.get_by_role("button", name="Change status").click()
    expect(page.get_by_text("Status changed.")).to_be_visible()
    created.refresh_from_db()
    assert created.status == Status.RESOLVED

    # Close it from the list's bulk action.
    page.goto("/requests/?view=resolved")
    expect(page.get_by_role("heading", level=1, name="Resolved not closed")).to_be_visible()
    page.get_by_role("checkbox", name=f"Select {created.number}").check()
    if view.phone:
        page.get_by_role("button", name=re.compile("^Change selected tickets")).click()
    pick(field(page, "With the selected"), label="Close")
    page.get_by_role("button", name="Apply to selected").click()
    expect(page.get_by_text(re.compile(r"ticket.? changed\."))).to_be_visible()
    created.refresh_from_db()
    assert created.status == Status.CLOSED
    assert not page.console_errors


@pytest.mark.parametrize("viewport", [DESKTOP, NARROW], ids=["desktop", "phone"])
def test_complaint_is_reviewed_by_another_supervisor(page: Page, demo, viewport):
    """A complaint needs an independent supervisor's review before it can close."""
    from django.contrib.auth.models import Group
    from django.urls import reverse

    from desk.models import ComplaintDecision, ServiceRequest, Status

    author = "demo_client_services"
    subject = "Results late three times this month"
    try:
        complaint = ServiceRequest.objects.select_related("complaint_review__decided_by").get(
            subject=subject,
            is_complaint=True,
            status=Status.RESOLVED,
            complaint_review__decision=ComplaintDecision.INVESTIGATE,
            complaint_review__decided_by__username=author,
            complaint_review__reviewed_at__isnull=True,
        )
    except ServiceRequest.DoesNotExist:
        pytest.fail(f"Expected demo complaint {subject!r} to be resolved and awaiting review.")

    detail_url = reverse("desk:request-detail", args=[complaint.pk])
    review_url = reverse("desk:complaint-review", args=[complaint.pk])
    page.set_viewport_size(viewport)
    sign_in(page, author, demo.password)
    assert page.goto(review_url).status == 403

    # The decision author still cannot review after gaining the supervisor role.
    complaint.complaint_review.decided_by.groups.add(Group.objects.get(name="supervisor"))
    page.goto(detail_url)
    record = page.get_by_role("region", name="Complaint", exact=True)
    expect(record).to_contain_text(
        "You recorded the decision, so another supervisor must review it."
    )
    expect(record.get_by_role("link", name="Review", exact=True)).to_have_count(0)
    assert page.goto(review_url).status == 403

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    page.get_by_role("link", name=re.compile("^Complaints awaiting my review")).click()
    page.get_by_role("link", name=complaint.number, exact=True).click()

    status = page.get_by_role("link", name="Status", exact=True)
    status.click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("radio", name="Closed", exact=True).check()
    dialog.get_by_role("button", name="Change status").click()
    expect(dialog).to_contain_text("This complaint closes only after a supervisor has reviewed it.")
    dialog.get_by_role("button", name="Close form", exact=True).click()
    discard = page.get_by_role("dialog", name="Discard unsaved changes?")
    discard.get_by_role("button", name="Discard changes", exact=True).click()
    expect(dialog).to_have_count(0)

    record.get_by_role("link", name="Review", exact=True).click()
    expect(dialog).to_contain_text("Investigate")
    note = "Cause and action checked with the courier schedule."
    field(dialog, "Review note").fill(note)
    dialog.get_by_role("button", name="Approve review").click()
    expect(page.get_by_text("Complaint reviewed.")).to_be_visible()
    expect(record).to_contain_text("Demo Supervisor")
    expect(record).to_contain_text(note)
    expect(record.get_by_role("link", name="Review", exact=True)).to_have_count(0)

    status.click()
    dialog.get_by_role("radio", name="Closed", exact=True).check()
    dialog.get_by_role("button", name="Change status").click()
    expect(page.get_by_text("This ticket is closed.", exact=False)).to_be_visible()
    complaint.refresh_from_db()
    assert complaint.status == Status.CLOSED


def test_unsent_ticket_entry_survives_declining_an_assignment(page: Page, demo):
    from desk.models import ServiceRequest

    ticket = ServiceRequest.objects.filter(
        status="open",
        team__memberships__user__username="demo_client_services",
        assignee__isnull=True,
    ).first()
    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/requests/{ticket.pk}/")
    composer = page.locator("form.vr-composer")
    field(composer, "Message").fill("Please call the synthetic office back.")
    composer.locator("input[type=file]").set_input_files(
        {"name": "call.txt", "mimeType": "text/plain", "buffer": b"Synthetic call log."}
    )
    take = page.get_by_role("button", name="Take it")
    page.once("dialog", lambda prompt: prompt.dismiss())
    take.click()
    expect(take).to_be_enabled()
    assert take.locator("xpath=ancestor::form").get_attribute("aria-busy") is None
    page.get_by_role("link", name="Assign", exact=True).click()
    dialog = page.get_by_role("dialog")
    pick(field(dialog, "Assign to"), label="Demo Client services (Client services)")
    prompts = []

    def keep_draft(prompt):
        prompts.append(prompt.message)
        prompt.dismiss()

    revision = ticket.revision
    page.once("dialog", keep_draft)
    dialog.get_by_role("button", name="Assign").click()
    expect(dialog.get_by_role("button", name="Assign")).to_be_enabled()
    assert prompts == ["Discard the unsent ticket entry and its selected files to continue?"]
    ticket.refresh_from_db()
    assert ticket.revision == revision
    expect(composer.locator("textarea[name=body]")).to_have_value(
        "Please call the synthetic office back."
    )
    assert composer.locator("input[type=file]").evaluate("el => el.files[0].name") == "call.txt"
    page.once("dialog", lambda prompt: prompt.accept())
    dialog.get_by_role("button", name="Assign").click()
    expect(page.get_by_text("Assignment changed.")).to_be_visible()
    ticket.refresh_from_db()
    assert ticket.revision == revision + 1


def test_a_refused_change_whose_tickets_left_the_list_says_why(page: Page, demo, view: View):
    """A change to several tickets refused after its tickets left the view (someone else moved
    them meanwhile) draws an empty list, with a notice above it saying nothing was changed and
    why (docs/pages/desk/request-list.json, Apply to selected)."""
    from accounts.models import User
    from desk import services
    from desk.models import ServiceRequest, Status
    from desk.selectors import staff_requests

    reader = User.objects.get(username="demo_client_services")
    supervisor = User.objects.get(username="demo_supervisor")
    ticket = staff_requests(reader).filter(status=Status.OPEN).order_by("pk").first()
    services.change_status(
        actor=supervisor,
        request=ticket,
        expected_revision=ticket.revision,
        status=Status.WAITING_CLIENT,
    )
    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/requests/?view=waiting-client&q={ticket.number}")
    page.get_by_role("checkbox", name=f"Select {ticket.number}").check()
    if view.phone:
        page.get_by_role("button", name=re.compile("^Change selected tickets")).click()
    ticket.refresh_from_db()
    services.change_status(  # another person answers the client: it leaves Waiting on client
        actor=supervisor, request=ticket, expected_revision=ticket.revision, status=Status.OPEN
    )
    page.get_by_role("button", name="Apply to selected").click()  # nothing chosen: refused
    notice = page.get_by_role("alert").filter(has_text="Nothing was changed")
    expect(notice).to_be_visible()
    expect(notice).to_contain_text("Assign to: Choose a team or a person.")
    box = notice.bounding_box()
    assert box and box["x"] >= 0 and box["x"] + box["width"] <= view.viewport["width"]
    assert ServiceRequest.objects.get(pk=ticket.pk).assignee_id == ticket.assignee_id
    assert not page.console_errors
