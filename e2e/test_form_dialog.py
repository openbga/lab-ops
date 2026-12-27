"""Shared form dialogs keep page context, input, keyboard access and real POST semantics."""

import io
import re

import pytest
from agreements_dialogs import agreement_surfaces
from approval_dialogs import approval_surfaces
from change_dialogs import change_surfaces
from checklist_dialogs import checklist_surfaces
from conftest import NARROW
from continuity_dialogs import continuity_surfaces
from declaration_dialogs import declaration_surfaces
from disclosure_dialogs import disclosure_surfaces
from django.urls import reverse
from equipment_dialogs import equipment_surfaces
from helpers import field, sign_in
from incident_dialogs import incident_surfaces
from indicator_dialogs import indicator_surfaces
from labeval_dialogs import labeval_surfaces
from mail_dialogs import mail_surfaces
from management_dialogs import management_surfaces
from personnel_dialogs import personnel_surfaces
from pickup_dialogs import pickup_surfaces
from PIL import Image
from playwright.sync_api import Locator, Page, expect
from privacy_dialogs import privacy_surfaces
from proficiency_dialogs import proficiency_surfaces
from test_emergency_access import hidden_patient_row
from test_webhooks import RECEIVER, RECEIVER_URL, allow_receiver

from core.form_surfaces import FORM_SURFACES

pytestmark = pytest.mark.django_db(transaction=True)


def open_client_form(page: Page, sign_in_as) -> tuple[Locator, Locator, str]:
    sign_in_as("account_manager")
    page.goto(reverse("clients:client-list"))
    origin = page.url
    trigger = page.get_by_role("link", name="New organization", exact=True).first
    trigger.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-title")).to_have_text("New client organization")
    expect(field(dialog, "Organization name")).to_be_focused()
    return dialog, trigger, origin


def no_document_overflow(page: Page):
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
    ), "The dialog must not introduce horizontal document scrolling."


def test_first_edit_waits_for_slow_form_initialization_without_losing_input(page: Page, sign_in_as):
    """A delayed fragment must finish initializing before its first field accepts typing."""
    from clients.models import Client

    sign_in_as("account_manager")
    page.goto(reverse("clients:client-list"))
    page.evaluate("htmx.config.defaultSettleDelay = 1000")
    page.get_by_role("link", name="New organization", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    code = field(dialog, "Account code")
    expect(code).to_be_disabled()
    # Start with a field other than the autofocus target. Late focus must not steal typing.
    code.fill("SLOW-1")
    expect(code).to_have_value("SLOW-1")
    expect(code).to_be_focused()
    field(dialog, "Organization name").fill("E2E slow dialog initialization")
    dialog.get_by_role("button", name="Create organization", exact=True).click()
    expect(dialog).to_be_hidden()
    assert Client.objects.get(name="E2E slow dialog initialization").account_number == "SLOW-1"


def test_link_preserves_context_and_desktop_dialog_maximizes_restores_and_returns_focus(
    page: Page, sign_in_as
):
    dialog, trigger, origin = open_client_form(page, sign_in_as)
    expect(page).to_have_url(origin)
    frame = dialog.locator(".modal-content")
    normal = frame.bounding_box()
    viewport = page.viewport_size
    assert normal and viewport
    assert normal["x"] >= 23 and normal["y"] >= 23, normal
    assert normal["width"] <= viewport["width"] - 47, normal
    assert normal["height"] <= viewport["height"] - 47, normal
    no_document_overflow(page)

    maximize = dialog.locator("[data-vr-form-maximize]")
    maximize.click()
    expect(dialog.locator(".modal-dialog")).to_have_class(
        re.compile(r"(?:^|\s)modal-fullscreen(?:\s|$)")
    )
    full = frame.bounding_box()
    assert full
    assert full["x"] == pytest.approx(0, abs=1)
    assert full["y"] == pytest.approx(0, abs=1)
    assert full["width"] == pytest.approx(viewport["width"], abs=1)
    assert full["height"] == pytest.approx(viewport["height"], abs=1)
    maximize.click()
    expect(dialog.locator(".modal-dialog")).not_to_have_class(
        re.compile(r"(?:^|\s)modal-fullscreen(?:\s|$)")
    )
    restored = frame.bounding_box()
    assert restored
    assert restored["width"] == pytest.approx(normal["width"], abs=1)
    assert restored["x"] == pytest.approx(normal["x"], abs=1)

    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page).to_have_url(origin)
    expect(trigger).to_be_focused()
    assert page.console_errors == []


def test_narrow_form_is_fullscreen_and_keeps_fields_and_actions_inside_viewport(
    page: Page, sign_in_as
):
    page.set_viewport_size(NARROW)
    dialog, _trigger, origin = open_client_form(page, sign_in_as)
    frame = dialog.locator(".modal-content").bounding_box()
    assert frame
    assert frame["x"] == pytest.approx(0, abs=1)
    assert frame["y"] == pytest.approx(0, abs=1)
    assert frame["width"] == pytest.approx(NARROW["width"], abs=1)
    assert frame["height"] == pytest.approx(NARROW["height"], abs=1)
    no_document_overflow(page)
    field(dialog, "Internal notes").fill("Synthetic narrow-screen notes")
    save = dialog.get_by_role("button", name="Create organization", exact=True)
    save.scroll_into_view_if_needed()
    bounds = save.bounding_box()
    assert bounds and bounds["x"] >= 0
    assert bounds["x"] + bounds["width"] <= NARROW["width"] + 1
    assert bounds["y"] + bounds["height"] <= NARROW["height"] + 1
    expect(page).to_have_url(origin)
    assert page.console_errors == []


def test_dirty_dialog_keeps_edits_until_discard_is_explicit(page: Page, sign_in_as):
    from clients.models import Client

    dialog, trigger, origin = open_client_form(page, sign_in_as)
    name = "E2E unsaved modal organization"
    field(dialog, "Organization name").fill(name)
    dialog.locator("[data-vr-form-close]").click()
    confirm = page.get_by_role("dialog", name="Discard unsaved changes?")
    keep = confirm.get_by_role("button", name="Keep editing", exact=True)
    expect(keep).to_be_focused()  # the safe choice takes the focus
    keep.click()
    expect(confirm).to_be_hidden()
    expect(field(dialog, "Organization name")).to_have_value(name)
    expect(dialog).to_be_visible()

    page.keyboard.press("Escape")
    discard = confirm.get_by_role("button", name="Discard changes", exact=True)
    expect(discard).to_be_visible()
    discard.click()
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    expect(page).to_have_url(origin)
    assert not Client.objects.filter(name=name).exists()

    trigger.click()
    expect(dialog).to_be_visible()
    expect(field(dialog, "Organization name")).to_have_value("")
    assert page.console_errors == []


def test_invalid_post_preserves_input_then_save_follows_server_redirect(page: Page, sign_in_as):
    from clients.models import Client

    dialog, _trigger, origin = open_client_form(page, sign_in_as)
    name = "E2E validated modal organization"
    field(dialog, "Organization name").fill(name)
    field(dialog, "Account code").fill("MODAL-1")
    field(dialog, "General email").fill("invalid-email")
    dialog.get_by_role("button", name="Create organization", exact=True).click()
    email = field(dialog, "General email")
    expect(email).to_have_attribute("aria-invalid", "true")
    expect(email).to_be_focused()
    expect(field(dialog, "Organization name")).to_have_value(name)
    expect(field(dialog, "Account code")).to_have_value("MODAL-1")
    expect(email).to_have_value("invalid-email")
    expect(page).to_have_url(origin)
    assert not Client.objects.filter(name=name).exists()

    email.fill("modal-organization@example.invalid")
    dialog.get_by_role("button", name="Create organization", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(f"{name} added.", exact=True)).to_be_visible()
    client = Client.objects.get(name=name)
    expect(page).to_have_url(
        re.compile(re.escape(reverse("clients:client-detail", args=[client.pk])) + r"$")
    )
    assert client.email == "modal-organization@example.invalid"
    assert page.console_errors == []


def test_direct_form_url_opens_dialog_and_cancel_returns_to_its_list(page: Page, sign_in_as):
    sign_in_as("account_manager")
    path = reverse("clients:client-create")
    page.goto(path)
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-title")).to_have_text("New client organization")
    expect(field(dialog, "Organization name")).to_be_visible()
    expect(page).to_have_url(re.compile(re.escape(path) + r"$"))
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    expect(page).to_have_url(re.compile(re.escape(reverse("clients:client-list")) + r"$"))
    expect(
        page.get_by_role("heading", name="Client organizations", exact=True, level=1)
    ).to_be_visible()
    expect(dialog).to_be_hidden()
    assert page.console_errors == []


def test_dialog_blocks_background_focus_and_traps_keyboard_in_both_directions(
    page: Page, sign_in_as
):
    dialog, trigger, _origin = open_client_form(page, sign_in_as)
    # Check inertness and actual focus without coupling to the shell wrapper IDs.
    assert trigger.evaluate("el => Boolean(el.closest('[inert]'))")
    trigger.evaluate("el => el.focus()")
    expect(trigger).not_to_be_focused()
    assert dialog.evaluate("el => el.contains(document.activeElement)"), page.evaluate(
        "({tag: document.activeElement.tagName, id: document.activeElement.id})"
    )

    controls = dialog.locator(
        'a[href], button:not([disabled]), input:not([type="hidden"]):not([disabled]), '
        'select:not([disabled]), textarea:not([disabled]), [tabindex="0"]'
    ).filter(visible=True)
    last = controls.last
    last.focus()
    page.keyboard.press("Tab")
    assert dialog.evaluate("el => el.contains(document.activeElement)"), page.evaluate(
        "({tag: document.activeElement.tagName, id: document.activeElement.id})"
    )
    expect(last).not_to_be_focused()
    first = controls.first
    first.focus()
    page.keyboard.press("Shift+Tab")
    assert dialog.evaluate("el => el.contains(document.activeElement)"), page.evaluate(
        "({tag: document.activeElement.tagName, id: document.activeElement.id})"
    )
    expect(first).not_to_be_focused()
    assert page.console_errors == []


def test_logo_upload_in_dialog_refuses_a_bad_file_and_keeps_the_dialog_open(page: Page, sign_in_as):
    from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory

    sign_in_as("admin")
    page.goto(reverse("lab-profile", args=[INITIAL_LABORATORY_ID]))
    laboratory = PerformingLaboratory.objects.get(pk=INITIAL_LABORATORY_ID)
    origin = page.url
    seeded = laboratory.logo_id
    page.get_by_role("link", name="Replace logo", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    upload = dialog.locator("input[type=file]")
    upload.set_input_files({"name": "logo.png", "mimeType": "image/png", "buffer": b"not an image"})
    dialog.get_by_role("button", name="Replace logo", exact=True).click()
    expect(dialog).to_contain_text("This file could not be read.")
    expect(dialog).to_be_visible()
    laboratory.refresh_from_db()
    assert laboratory.logo_id == seeded

    buffer = io.BytesIO()
    Image.new("RGB", (300, 100), (20, 90, 140)).save(buffer, format="PNG")
    upload.set_input_files(
        {"name": "wide.png", "mimeType": "image/png", "buffer": buffer.getvalue()}
    )
    dialog.get_by_role("button", name="Replace logo", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Logo saved.")).to_be_visible()
    expect(page).to_have_url(origin)
    laboratory.refresh_from_db()
    assert laboratory.logo_id != seeded
    assert page.console_errors == []


def test_edit_dialog_from_the_record_page_reopens_on_error_and_saves_with_a_reason(
    page: Page, sign_in_as
):
    from clients.models import Client

    sign_in_as("client_services")
    client = Client.objects.get(name="Example Family Clinic")
    path = reverse("clients:client-detail", args=[client.pk])
    page.goto(path)
    trigger = page.get_by_role("link", name="Edit organization", exact=True)
    trigger.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-title")).to_have_text("Edit Example Family Clinic")
    field(dialog, "Main phone").fill("555-0199")
    # A change needs its reason; the refused save reopens the dialog with the same input.
    dialog.get_by_role("button", name="Save changes", exact=True).click()
    reason = field(dialog, "Reason for change")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    expect(field(dialog, "Main phone")).to_have_value("555-0199")
    client.refresh_from_db()
    assert client.phone != "555-0199"

    reason.fill("Synthetic phone change confirmed with the clinic.")
    dialog.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_text("Changes recorded with their reason.", exact=True)).to_be_visible()
    expect(dialog).to_be_hidden()
    expect(page).to_have_url(re.compile(re.escape(path) + r"$"))
    expect(page.get_by_role("main")).to_contain_text("555-0199")
    client.refresh_from_db()
    assert client.phone == "555-0199"
    assert page.console_errors == []


def file_on(request):
    """A file on a note of `request`, through the attachments service (M2-B)."""
    import io

    from PIL import Image

    from accounts.models import User
    from attachments.inspection import inspect_bytes
    from attachments.services import add_entry_with_files

    buffer = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buffer, format="PNG")
    request.refresh_from_db()
    entry = add_entry_with_files(
        actor=User.objects.get(username="demo_client_services"),
        request=request,
        kind="note",
        body="Synthetic.",
        expected_revision=request.revision,
        files=[inspect_bytes("scan.png", buffer.getvalue())],
    )
    return entry.attachments.get()


def _desk_records(client):
    """Records the request desk's dialogs open on, as demo_admin (admin and supervisor) sees
    them: a request, a complaint it may record (as a supervisor), one it may review, a reply to
    withdraw, its own saved view and a team. Created through the services."""
    from accounts.models import User
    from desk import saved_views, services
    from desk.models import ComplaintDecision, EntryKind, ServiceRequest
    from taxonomy.models import RequestCategory
    from teams.models import Team

    admin = User.objects.get(username="demo_admin")
    category = RequestCategory.objects.filter(parent__isnull=False, is_restricted=False).first()
    made = services.create_request(
        actor=admin,
        category=category,
        subject="E2E dialog request",
        client=client,
        first_entry_kind=EntryKind.REPLY,
        first_entry_body="Synthetic.",
        channel="phone",
    )
    complaint = services.create_request(
        actor=admin,
        category=category,
        subject="E2E dialog complaint",
        first_entry_kind=EntryKind.NOTE,
        first_entry_body="Synthetic.",
        channel="phone",
    )
    services.set_complaint(
        actor=admin, request=complaint, expected_revision=1, is_complaint=True, reason="E2E"
    )
    decided = ServiceRequest.objects.filter(
        complaint_review__decision=ComplaintDecision.INVESTIGATE
    )
    review_target = decided.exclude(complaint_review__decided_by=admin).first() or complaint
    reply = made.entries.get(kind=EntryKind.REPLY)
    view = saved_views.create_view(
        actor=admin, name="E2E dialog view", shared_with="private", params={"view": "all"}
    )
    return made, complaint, review_target, reply, view, Team.objects.get(is_default=True)


def nonconformance_surfaces():
    """Form surfaces of the optional nonconformance module (on in the demo), each on a record whose
    state offers that form to the administrator (a supervisor who owns none of them)."""
    from accounts.models import User
    from attachments.inspection import inspect_bytes
    from core.modules import MODULES
    from desk.services import create_request
    from links.models import ExternalSystem
    from nonconformance import capa_services, services
    from nonconformance.models import (
        ActionStatus,
        CorrectiveAction,
        Nonconformance,
        ServiceRisk,
        Status,
    )
    from taxonomy.models import RequestCategory

    admin = User.objects.get(username="demo_admin")
    agent = User.objects.get(username="demo_client_services")
    # The seed's recurrence story adds a second open record with no owner: take the first.
    unowned = Nonconformance.objects.filter(status=Status.OPEN, owner__isnull=True).order_by("pk")[
        0
    ]
    closed = Nonconformance.objects.filter(status=Status.CLOSED).first()
    action = CorrectiveAction.objects.filter(status=ActionStatus.OPEN).first()
    ticket = create_request(
        actor=agent,
        category=RequestCategory.objects.get(key="complaint"),
        subject="E2E surface complaint",
        first_entry_kind="note",
        first_entry_body="Synthetic.",
        channel="phone",
    )
    link = services.link_ticket(
        actor=admin,
        nc=unowned,
        expected_revision=unowned.revision,
        request=ticket,
        reason="Keep the original complaint with the nonconformance.",
    )
    unowned.refresh_from_db()
    record_file = services.add_files(
        actor=admin,
        nc=unowned,
        expected_revision=unowned.revision,
        description="Synthetic.",
        files=[inspect_bytes("log.txt", b"Synthetic log.\n")],
        reason="Keep the bench log as evidence for the investigation.",
    )[0]
    unowned.refresh_from_db()
    external = services.link_record(
        actor=admin,
        nc=unowned,
        expected_revision=unowned.revision,
        system=ExternalSystem.objects.get(key="lis"),
        record_type="order",
        identifier="ORD-TEST-000900",
        role="involved",
        reason="Identify the order examined during the investigation.",
    )
    unowned.refresh_from_db()
    other = services.raise_nonconformance(
        actor=admin,
        owner=agent,
        title="E2E surface related record",
        description="Synthetic.",
        source="internal",
        severity="minor",
    )
    relation = services.add_relation(
        actor=admin,
        nc=unowned,
        expected_revision=unowned.revision,
        other=other,
        relation="related",
        reason="Both records concern the same bench check.",
    )
    ready = services.raise_nonconformance(
        actor=admin,
        owner=agent,
        title="E2E surface record",
        description="Synthetic.",
        source="internal",
        severity="minor",
    )
    ready = services.change_status(
        actor=agent,
        nc=ready,
        expected_revision=ready.revision,
        status=Status.VERIFICATION,
        reason="The investigation is complete and ready for verification.",
    )
    ready = services.record_impact(
        actor=agent,
        nc=ready,
        expected_revision=ready.revision,
        impact="not_applicable",
        impact_assessment="No results had been reported when the issue was found.",
        reason="Record the review of reported results before closing.",
    )
    ready = services.record_effectiveness(
        actor=agent,
        nc=ready,
        expected_revision=ready.revision,
        result="no_action_needed",
        note="The follow-up confirmed that the issue was limited to the practice run.",
    )
    # Closing a nonconformance needs its CAPA decision.
    ready = capa_services.record_no_capa(
        actor=admin,
        nc=ready,
        expected_revision=ready.revision,
        note="The practice-run issue was isolated and needs no CAPA.",
    ).nonconformance
    ready.refresh_from_db()
    assert closed is not None and action is not None
    record = unowned.pk
    on = {
        "edit": record,
        "owner": record,
        "status": record,
        "investigation": record,
        "impact": record,
        "action-add": record,
        "ticket-link": record,
        "files-add": record,
        "record-link": record,
        "relation-add": record,
        "effectiveness": ready.pk,
        "close": ready.pk,
        "reopen": closed.pk,
    }
    surfaces = {
        f"nonconformance:{name}": reverse(f"nonconformance:{name}", args=[pk])
        for name, pk in on.items()
    }
    for name in ("action-edit", "action-done", "action-cancel"):
        surfaces[f"nonconformance:{name}"] = reverse(
            f"nonconformance:{name}", args=[action.nonconformance_id, action.pk]
        )
    surfaces["nonconformance:file-withdraw"] = reverse(
        "nonconformance:file-withdraw", args=[record, record_file.pk]
    )
    return {
        **surfaces,
        "nonconformance:record-unlink": reverse(
            "nonconformance:record-unlink", args=[record, external.pk]
        ),
        "nonconformance:relation-remove": reverse(
            "nonconformance:relation-remove", args=[record, relation.pk]
        ),
        "nonconformance:risk-create": reverse("nonconformance:risk-create"),
        "nonconformance:risk-review": reverse(
            "nonconformance:risk-review", args=[ServiceRisk.objects.get().pk]
        ),
        "nonconformance:create": reverse("nonconformance:create"),
        "nonconformance:from-ticket": reverse("nonconformance:from-ticket", args=[ticket.pk]),
        "nonconformance:ticket-unlink": reverse(
            "nonconformance:ticket-unlink", args=[record, link.pk]
        ),
        "lab-module": reverse("lab-module", args=[next(iter(MODULES))]),
    }


def capa_surfaces():
    """Form surfaces of CAPAs, each on a record whose state offers that form to the administrator
    (a supervisor), built through the CAPA services: a CAPA in each stage of its life, an action
    waiting for approval, an open action of the demonstration's courier CAPA, a current link, and
    the unowned open nonconformance."""
    from datetime import timedelta

    from django.utils import timezone

    from accounts.models import User
    from nonconformance import capa_services, services
    from nonconformance.models import (
        CapaAction,
        CapaActionExtension,
        CapaActionState,
        CapaLink,
        ExtensionState,
        Nonconformance,
        Status,
    )

    admin = User.objects.get(username="demo_admin")
    agent = User.objects.get(username="demo_client_services")
    supervisor = User.objects.get(username="demo_supervisor")
    unowned = Nonconformance.objects.filter(status=Status.OPEN, owner__isnull=True).order_by("pk")[
        0
    ]

    def fresh(capa):
        return type(capa).objects.get(pk=capa.pk)

    def stage(title, *, through):
        """A CAPA owned by the agent, taken through `through`: raised, planned (an action waits for
        approval), sent, approved, done (its action marked done by its person, the agent, waiting
        to be verified), checked (the action verified by the supervisor, in Effectiveness check),
        effective, or closed."""
        order = [
            "raised",
            "planned",
            "sent",
            "approved",
            "done",
            "checked",
            "effective",
            "closed",
        ]
        reached = order.index(through)
        capa = capa_services.raise_capa(
            actor=supervisor, title=title, problem="Synthetic.", origin="trend", owner=agent
        )
        if reached < 1:
            return capa
        capa = capa_services.record_investigation(
            actor=supervisor,
            capa=capa,
            expected_revision=capa.revision,
            extent="",
            risk_level="",
            risk_reasoning="",
            root_cause="Synthetic cause.",
            root_cause_method="",
            reason="Record the cause identified during the investigation.",
        )
        action = capa_services.add_action(
            actor=supervisor,
            capa=capa,
            expected_revision=fresh(capa).revision,
            kind="corrective",
            description=f"Synthetic action of {title}.",
            owner=agent,
            due_on=timezone.localdate() + timedelta(days=7),
            done_when="Synthetic evidence.",
            reason="Assign a corrective action to address the documented cause.",
        )
        capa = capa_services.plan_check(
            actor=supervisor,
            capa=fresh(capa),
            expected_revision=fresh(capa).revision,
            check_plan="Synthetic: read the log for a month.",
            check_from=timezone.localdate(),
            reason="Define how to check whether the correction worked.",
        )
        if reached >= 2:
            capa = capa_services.submit_plan(
                actor=supervisor,
                capa=capa,
                expected_revision=capa.revision,
                note="The action and effectiveness check are ready for approval.",
            )
        if reached >= 3:
            capa = capa_services.approve_plan(
                actor=admin,
                capa=capa,
                expected_revision=capa.revision,
                reason="The proposed action addresses the documented cause.",
            )
        if reached >= 4:
            capa = fresh(capa)
            capa_services.finish_action(
                actor=agent,
                capa=capa,
                expected_revision=capa.revision,
                action=action,
                note="Completed the correction and filed the evidence with the bench log.",
            )
        if reached >= 5:
            capa = fresh(capa)
            capa_services.verify_action(
                actor=supervisor,
                capa=capa,
                expected_revision=capa.revision,
                action=action,
                result="verified",
                note="The bench log and filed evidence confirm the action was completed.",
            )
            capa = fresh(capa)
            capa = capa_services.change_status(
                actor=admin,
                capa=capa,
                expected_revision=capa.revision,
                status="effectiveness_check",
                reason="The completed action was verified and is ready for the planned check.",
            )
        if reached >= 6:
            capa = capa_services.record_effectiveness(
                actor=supervisor,
                capa=fresh(capa),
                expected_revision=fresh(capa).revision,
                result="effective",
                note="The follow-up log showed no repeat of the issue.",
            )
        if reached >= 7:
            capa = capa_services.close(
                actor=admin,
                capa=fresh(capa),
                expected_revision=fresh(capa).revision,
                note="The verified action passed the planned effectiveness check.",
            )
        return fresh(capa)

    draft = stage("E2E surface CAPA draft", through="planned")
    waiting = CapaAction.objects.get(capa=draft, state=CapaActionState.PLANNED)
    linked_record = services.raise_nonconformance(
        actor=admin,
        owner=agent,
        title="E2E surface CAPA link",
        description="Synthetic.",
        source="internal",
        severity="minor",
    )
    capa_services.link_nonconformance(
        actor=admin,
        capa=fresh(draft),
        expected_revision=fresh(draft).revision,
        nc=linked_record,
        reason="The CAPA addresses the problem recorded in this nonconformance.",
    )
    link = CapaLink.objects.get(capa=draft, nonconformance=linked_record, removed_at__isnull=True)
    sent = stage("E2E surface CAPA sent", through="sent")
    checking = stage("E2E surface CAPA checking", through="checked")
    done = stage("E2E surface CAPA done", through="done")
    to_verify = CapaAction.objects.get(capa=done, state=CapaActionState.DONE)
    ready = stage("E2E surface CAPA ready", through="effective")
    closed = stage("E2E surface CAPA closed", through="closed")
    working = CapaAction.objects.filter(state=CapaActionState.OPEN).exclude(
        capa__in=[draft, sent, done, checking, ready, closed]
    )
    # One with no request for more time waiting (the form asking for it), and the request that
    # waits on the courier CAPA's third action, asked by the agent (the administrator decides it).
    open_action = working.exclude(extensions__state=ExtensionState.ASKED).order_by("pk").first()
    assert open_action is not None
    waiting_request = CapaActionExtension.objects.get(state=ExtensionState.ASKED)
    # Evidence on that open action: a file and a linked record, added by the administrator (a
    # supervisor, who may add, remove and withdraw).
    from attachments.inspection import inspect_bytes
    from links.models import ExternalSystem
    from nonconformance.models import CapaEvidenceFile, CapaEvidenceLink

    open_capa = fresh(open_action.capa)
    capa_services.add_evidence_files(
        actor=admin,
        capa=open_capa,
        expected_revision=open_capa.revision,
        action=open_action,
        description="Synthetic.",
        files=[inspect_bytes("evidence.txt", b"Synthetic evidence.\n")],
        reason="Keep the action's evidence log for verification.",
    )
    open_capa = fresh(open_capa)
    capa_services.link_evidence_record(
        actor=admin,
        capa=open_capa,
        expected_revision=open_capa.revision,
        action=open_action,
        system=ExternalSystem.objects.get(key="lis"),
        record_type="order",
        identifier="ORD-TEST-000901",
        reason="Reference the test order for the completed action.",
    )
    evidence_file = CapaEvidenceFile.objects.get(action=open_action, original_name="evidence.txt")
    evidence_link = CapaEvidenceLink.objects.get(
        action=open_action, link__identifier="ORD-TEST-000901"
    )

    def url(name, *args):
        return reverse(f"nonconformance:{name}", args=list(args))

    # The seed's trend rules: one waiting trend and a rule in use.
    from nonconformance.models import Trend, TrendRule

    waiting_trend = Trend.objects.filter(decision="").order_by("pk").first()
    rule = TrendRule.objects.filter(retired_at__isnull=True).order_by("pk").first()
    assert waiting_trend is not None and rule is not None

    # The seed's recurrence story: one possible recurrence waiting for its decision.
    from nonconformance.models import PossibleRecurrence

    waiting_mark = PossibleRecurrence.objects.filter(decision="").order_by("pk").first()
    assert waiting_mark is not None

    return {
        "nonconformance:trend-rule-create": url("trend-rule-create"),
        "nonconformance:trend-rule-edit": url("trend-rule-edit", rule.pk),
        "nonconformance:trend-rule-retire": url("trend-rule-retire", rule.pk),
        "nonconformance:trend-capa": url("trend-capa", waiting_trend.pk),
        "nonconformance:trend-decision": url("trend-decision", waiting_trend.pk),
        "nonconformance:recurrence-decision": url("recurrence-decision", waiting_mark.pk),
        "nonconformance:capa-create": url("capa-create"),
        "nonconformance:capa-from-nc": url("capa-from-nc", unowned.pk),
        "nonconformance:capa-decision": url("capa-decision", unowned.pk),
        "nonconformance:capa-edit": url("capa-edit", draft.pk),
        "nonconformance:capa-owner": url("capa-owner", draft.pk),
        "nonconformance:capa-status": url("capa-status", draft.pk),
        "nonconformance:capa-investigation": url("capa-investigation", draft.pk),
        "nonconformance:capa-link": url("capa-link", draft.pk),
        "nonconformance:capa-unlink": url("capa-unlink", draft.pk, link.pk),
        "nonconformance:capa-action-add": url("capa-action-add", draft.pk),
        "nonconformance:capa-action-edit": url("capa-action-edit", draft.pk, waiting.pk),
        "nonconformance:capa-action-remove": url("capa-action-remove", draft.pk, waiting.pk),
        "nonconformance:capa-action-done": url(
            "capa-action-done", open_action.capa_id, open_action.pk
        ),
        "nonconformance:capa-action-verify": url("capa-action-verify", done.pk, to_verify.pk),
        "nonconformance:capa-evidence-add": url(
            "capa-evidence-add", open_action.capa_id, open_action.pk
        ),
        "nonconformance:capa-evidence-link": url(
            "capa-evidence-link", open_action.capa_id, open_action.pk
        ),
        "nonconformance:capa-evidence-unlink": url(
            "capa-evidence-unlink", open_action.capa_id, evidence_link.pk
        ),
        "nonconformance:capa-evidence-withdraw": url(
            "capa-evidence-withdraw", open_action.capa_id, evidence_file.pk
        ),
        "nonconformance:capa-action-extend": url(
            "capa-action-extend", open_action.capa_id, open_action.pk
        ),
        "nonconformance:capa-extension-decide": url(
            "capa-extension-decide", waiting_request.action.capa_id, waiting_request.pk
        ),
        "nonconformance:capa-check-plan": url("capa-check-plan", draft.pk),
        "nonconformance:capa-submit": url("capa-submit", draft.pk),
        "nonconformance:capa-return": url("capa-return", sent.pk),
        "nonconformance:capa-approve": url("capa-approve", sent.pk),
        "nonconformance:capa-reject": url("capa-reject", sent.pk),
        "nonconformance:capa-effectiveness": url("capa-effectiveness", checking.pk),
        "nonconformance:capa-close": url("capa-close", ready.pk),
        "nonconformance:capa-reopen": url("capa-reopen", closed.pk),
    }


def _inbound_surfaces(settings):
    """Configure a synthetic caller and a separate system still awaiting connection."""
    from datetime import timedelta

    from django.utils import timezone

    from accounts.models import User
    from inbound import services
    from inbound.models import Scope
    from links.models import ExternalSystem
    from webhooks.models import Event
    from webhooks.services import configure

    actor = User.objects.get(username="demo_admin")
    source = ExternalSystem.objects.create(key="dialog-source", name="Example orders")
    other = ExternalSystem.objects.create(key="dialog-other", name="Example collections")
    connection = services.connect(actor=actor, system_id=source.pk)
    allow_receiver(settings, source)
    configure(
        actor=actor,
        connection_id=connection.pk,
        destination=RECEIVER,
        events=[Event.OPENED],
        expected_revision=0,
        expected_url=RECEIVER_URL,
        reason="Register the example receiver.",
    )
    token, _ = services.issue_token(
        actor=actor,
        connection_id=connection.pk,
        scopes=[Scope.ORDERS],
        expires_at=timezone.now() + timedelta(days=2),
    )
    return {
        "inbound_admin:connect": reverse("inbound_admin:connect", args=[other.pk]),
        "inbound_admin:policy": reverse("inbound_admin:policy", args=[source.pk]),
        "inbound_admin:revoke": reverse("inbound_admin:revoke", args=[source.pk, token.pk]),
        "webhooks:configure": reverse("webhooks:configure", args=[source.pk, RECEIVER]),
        "webhooks:stop": reverse("webhooks:stop", args=[source.pk, RECEIVER]),
    }


def setup_and_link_surfaces(client, settings):
    """Form surfaces of setup and links, on records the demo seed made."""
    from accounts.models import User
    from desk.services import create_request
    from links.models import LinkAttachment
    from service_levels.models import BusinessCalendar, ServiceTarget
    from taxonomy.models import RequestCategory

    api = _inbound_surfaces(settings)

    calendar = BusinessCalendar.objects.first()
    attachment = LinkAttachment.objects.filter(client=client).first()
    request = create_request(
        actor=User.objects.get(username="demo_client_services"),
        category=RequestCategory.objects.get(key="missing-result"),
        subject="E2E surface request",
        first_entry_kind="note",
        first_entry_body="Synthetic.",
        channel="email",
    )
    return {
        "taxonomy:category-create": reverse("taxonomy:category-create"),
        "taxonomy:group-create": reverse("taxonomy:group-create"),
        "taxonomy:category-edit": reverse(
            "taxonomy:category-edit", args=[RequestCategory.objects.get(key="pickup").pk]
        ),
        "service_levels:target-create": reverse("service_levels:target-create"),
        "service_levels:target-edit": reverse(
            "service_levels:target-edit", args=[ServiceTarget.objects.first().pk]
        ),
        "service_levels:calendar-create": reverse("service_levels:calendar-create"),
        "service_levels:calendar-edit": reverse("service_levels:calendar-edit", args=[calendar.pk]),
        "service_levels:holiday-create": reverse(
            "service_levels:holiday-create", args=[calendar.pk]
        ),
        "service_levels:holiday-remove": reverse(
            "service_levels:holiday-remove", args=[calendar.holidays.first().pk]
        ),
        **api,
        "links:system-create": reverse("links:system-create"),
        "links:system-edit": reverse("links:system-edit", args=[attachment.link.system_id]),
        "link_records:request-link-add": reverse(
            "link_records:request-link-add", args=[request.pk]
        ),
        "link_records:client-link-add": reverse("link_records:client-link-add", args=[client.pk]),
        "link_records:attachment-remove": reverse(
            "link_records:attachment-remove", args=[attachment.pk]
        ),
        "link_records:link-edit": reverse("link_records:link-edit", args=[attachment.link_id]),
        "attachments:withdraw": reverse("attachments:withdraw", args=[file_on(request).pk]),
    }


def routing_surfaces(ticket, team):
    """Use a demonstration rule and table, with an additional placement and region grant."""
    from accounts.models import User
    from decision_tables.models import DecisionTable
    from locations.models import Region
    from region_access.services import add_grant
    from routing import placement
    from routing.models import Rule

    admin = User.objects.get(username="demo_admin")
    region = Region.objects.create(name="Example North")
    grant = add_grant(
        actor=admin,
        user_id=User.objects.get(username="demo_technical").pk,
        region_id=region.pk,
        reason="Cover the example region.",
    )
    placed = placement.save(
        actor=admin,
        definition=placement.Definition(
            name="Northern intake", team=str(team.pk), region=str(region.pk)
        ),
        reason="Place tickets from the example region.",
    )
    rule = Rule.objects.filter(placement=False, retired=False).first()
    table = DecisionTable.objects.get(name="Pickup teams and priorities")
    return {
        "desk:request-country": reverse("desk:request-country", args=[ticket.pk]),
        "locations:region-create": reverse("locations:region-create"),
        "locations:region-edit": reverse("locations:region-edit", args=[region.pk]),
        "locations:laboratory-create": reverse("locations:laboratory-create"),
        "locations:laboratory-edit": reverse(
            "locations:laboratory-edit", args=[team.laboratory_id]
        ),
        "teams:policy-edit": reverse("teams:policy-edit"),
        "region_access:policy-edit": reverse("region_access:policy-edit"),
        "region_access:grant-add": reverse("region_access:grant-add"),
        "region_access:grant-edit": reverse("region_access:grant-edit", args=[grant.pk]),
        "region_access:grant-remove": reverse("region_access:grant-remove", args=[grant.pk]),
        "routing:rule-create": reverse("routing:rule-create"),
        "routing:rule-change": reverse("routing:rule-change", args=[rule.pk]),
        "routing:rule-move": reverse("routing:rule-move", args=[rule.pk]),
        "routing:rule-retire": reverse("routing:rule-retire", args=[rule.pk]),
        "routing:placement-create": reverse("routing:placement-create"),
        "routing:placement-change": reverse("routing:placement-change", args=[placed.pk]),
        "routing:placement-retire": reverse("routing:placement-retire", args=[placed.pk]),
        "routing:placement-import": reverse("routing:placement-import"),
        "decision_tables:table-create": reverse("decision_tables:table-create"),
        "decision_tables:table-import": reverse("decision_tables:table-import", args=[table.pk]),
    }


def audit_review_surfaces():
    """Form surfaces of the audit review records, on the review the demonstration seed signed."""
    from audit_review.models import Review

    review = Review.objects.latest("id")
    return {
        "audit_review:review-create": reverse("audit_review:review-create"),
        "audit_review:review-note": reverse("audit_review:review-note", args=[review.pk]),
        "audit_review:review-interval": reverse("audit_review:review-interval"),
        "access_review:unused-period": reverse("access_review:unused-period"),
        "due:reminders": reverse("due:reminders"),
        "access_review:review-schedule": reverse("access_review:review-schedule", args=["staff"]),
    }


def documents_surfaces():
    """Form surfaces of the optional controlled documents module (on in the demo), each on a
    document in the state that offers that form: one with no version (edit, retire, upload), one
    with a draft (send, withdraw), one in review (approve) and one approved (set the date)."""
    from accounts.models import User
    from attachments.inspection import inspect_bytes
    from documents import services
    from documents.models import Document
    from documents.sample import text_pdf
    from teams.models import Team

    manager = User.objects.get(username="demo_supervisor")
    approver = User.objects.get(username="demo_technical")
    team = Team.objects.filter(is_active=True).first()

    def new(number):
        return services.create_document(
            actor=manager,
            number=number,
            title="E2E surface document",
            doc_type="procedure",
            owner_team=team,
        )

    def draft(document):
        document = Document.objects.get(pk=document.pk)
        return services.add_version(
            actor=manager,
            document=document,
            label="1",
            change_summary="Initial issue of the bench procedure.",
            upload=inspect_bytes("surface.pdf", text_pdf(["Synthetic surface document"])),
            expected_revision=document.revision,
        )

    def send(document, version):
        document = Document.objects.get(pk=document.pk)
        services.submit_version(
            actor=manager,
            document=document,
            version_id=version.pk,
            expected_revision=document.revision,
            reason="The bench procedure is ready for independent review.",
        )

    bare, drafted, reviewed, approved = (new(f"E2E-SURF-{n}") for n in range(1, 5))
    version_drafted = draft(drafted)
    version_reviewed = draft(reviewed)
    send(reviewed, version_reviewed)
    version_approved = draft(approved)
    send(approved, version_approved)
    document = Document.objects.get(pk=approved.pk)
    services.approve_version(
        actor=approver,
        document=document,
        version_id=version_approved.pk,
        expected_revision=document.revision,
        reason="The procedure and its file passed independent review.",
    )
    # The version in effect of a seeded form, which an approver reviews.
    in_effect = Document.objects.get(number="FRM-SR-004")
    version_in_effect = in_effect.versions.get(
        effective_from__isnull=False, retired_on__isnull=True
    )
    # The privacy policy, assigned for reading to two teams; its version in effect waits for
    # demo_client_services to acknowledge it.
    privacy = Document.objects.get(number="POL-PRIV-001")
    assignment = privacy.reading_assignments.filter(removed_at__isnull=True).order_by("pk").first()
    version_privacy = privacy.versions.get(effective_from__isnull=False, retired_on__isnull=True)
    return {
        "documents:create": reverse("documents:create"),
        "documents:edit": reverse("documents:edit", args=[bare.pk]),
        "documents:retire": reverse("documents:retire", args=[bare.pk]),
        "documents:version-add": reverse("documents:version-add", args=[bare.pk]),
        "documents:version-submit": reverse(
            "documents:version-submit", args=[drafted.pk, version_drafted.pk]
        ),
        "documents:version-withdraw": reverse(
            "documents:version-withdraw", args=[drafted.pk, version_drafted.pk]
        ),
        "documents:version-return": reverse(
            "documents:version-return", args=[reviewed.pk, version_reviewed.pk]
        ),
        "documents:version-approve": reverse(
            "documents:version-approve", args=[reviewed.pk, version_reviewed.pk]
        ),
        "documents:version-schedule": reverse(
            "documents:version-schedule", args=[approved.pk, version_approved.pk]
        ),
        "documents:review-period": reverse("documents:review-period", args=[bare.pk]),
        "documents:version-review": reverse(
            "documents:version-review", args=[in_effect.pk, version_in_effect.pk]
        ),
        "documents:reading-assign": reverse("documents:reading-assign", args=[bare.pk]),
        "documents:reading-remove": reverse(
            "documents:reading-remove", args=[privacy.pk, assignment.pk]
        ),
        "documents:acknowledge": reverse(
            "documents:acknowledge", args=[privacy.pk, version_privacy.pk]
        ),
    }


def training_surfaces():
    """The pending demonstration record offers both correction and review to the admin."""
    from training.models import TrainingRevision, TrainingType

    record = TrainingRevision.objects.get(kind=TrainingType.GENERAL).record_id
    return {
        "training:create": reverse("training:create"),
        "training:correct": reverse("training:correct", args=[record]),
        "training:review": reverse("training:review", args=[record]),
    }


def external_assessment_surfaces():
    from accounts.models import User
    from internal_audits import assessment_links
    from internal_audits.models import ExternalAssessment
    from nonconformance.models import Severity

    visit = ExternalAssessment.objects.get()
    finding = visit.findings.get()
    record = assessment_links.open_nonconformance(
        actor=User.objects.get(username="demo_supervisor"),
        assessment=visit,
        expected_revision=visit.revision,
        finding=finding,
        title="Handover sheets give different hours",
        description="Check the two copies of the service directory.",
        severity=Severity.MINOR,
        reason="Follow up the directory finding.",
    )
    link = finding.links.get(nonconformance=record)
    routes = {
        "assessment-create": [],
        "assessment-edit": [visit.pk],
        "external-finding-add": [visit.pk],
        "external-link-remove": [visit.pk, finding.pk, link.pk],
    }
    for action in ("edit", "complete", "withdraw", "nc", "capa"):
        routes[f"external-finding-{action}"] = [visit.pk, finding.pk]
    return {
        f"internal_audits:{name}": reverse(f"internal_audits:{name}", args=args)
        for name, args in routes.items()
    }


def internal_audit_surfaces():
    """Form surfaces of internal audits, each on a seeded audit in a state that offers that form to
    the supervisor, the lead auditor of every demonstration audit (the acknowledgement is the
    account manager's, the manager named on the reported audit): the planned audit, the one in
    progress (finished through the services so its report can be signed) and the reported one."""
    from django.urls import reverse

    from accounts.models import User
    from internal_audits import programme_services, services
    from internal_audits.models import (
        Answer,
        Audit,
        AuditFile,
        AuditStatus,
        ExaminedRecord,
        FindingLink,
        Programme,
    )

    lead = User.objects.get(username="demo_supervisor")
    programme = Programme.objects.order_by("pk").first()
    programme_item = programme.items.filter(removed_at__isnull=True).order_by("number").first()
    # The seeded programme is approved, which leaves nothing to sign: a new item moves it to
    # Changed since approval, and the approval form then opens.
    programme_services.add_item(
        actor=lead,
        programme=programme,
        expected_revision=programme.revision,
        area="Synthetic surface check",
        processes="",
        requirements="",
        audits_due=1,
        factors=[],
        reason="Include the newly introduced bench check in the audit programme.",
    )
    planned = Audit.objects.get(status=AuditStatus.PLANNED)
    progress = Audit.objects.get(status=AuditStatus.IN_PROGRESS)
    reported = Audit.objects.get(status=AuditStatus.REPORTED)
    for question in services.live_questions(progress).filter(answer=""):
        current = Audit.objects.get(pk=progress.pk)
        services.answer_question(
            actor=lead,
            audit=current,
            expected_revision=current.revision,
            question=question,
            answer=Answer.CONFORMING,
            reason="The sampled bench records met the checklist requirement.",
        )
    progress.refresh_from_db()
    services.prepare_report(
        actor=lead,
        audit=progress,
        expected_revision=progress.revision,
        summary="Synthetic review",
        reason="The checklist is complete and the report is ready for sign-off.",
    )
    question = services.live_questions(planned).order_by("number").first()
    finding = services.live_findings(progress).order_by("number").first()
    closing = services.live_findings(reported).order_by("number").first()
    link = FindingLink.objects.filter(finding=closing, removed_at__isnull=True).first()
    # The seeded audit in progress lists a record as examined and holds a file: the forms that
    # remove the one and withdraw the other open on them.
    examined = ExaminedRecord.objects.filter(audit=progress, removed_at__isnull=True).first()
    audit_file = AuditFile.objects.filter(audit=progress, withdrawn_at__isnull=True).first()

    def route(name, audit, *args):
        return reverse(f"internal_audits:{name}", args=[audit.pk, *args])

    return {
        "internal_audits:create": reverse("internal_audits:create"),
        "internal_audits:plan": route("plan", planned),
        "internal_audits:manager": route("manager", reported),
        "internal_audits:statement": route("statement", planned),
        "internal_audits:start": route("start", planned),
        "internal_audits:questions-add": route("questions-add", planned),
        "internal_audits:question-edit": route("question-edit", planned, question.pk),
        "internal_audits:question-remove": route("question-remove", planned, question.pk),
        "internal_audits:question-answer": route(
            "question-answer", progress, services.live_questions(progress).first().pk
        ),
        "internal_audits:finding-add": route("finding-add", progress),
        "internal_audits:finding-edit": route("finding-edit", progress, finding.pk),
        "internal_audits:finding-withdraw": route("finding-withdraw", progress, finding.pk),
        "internal_audits:finding-link": route("finding-link", progress, finding.pk),
        "internal_audits:finding-unlink": route("finding-unlink", reported, closing.pk, link.pk),
        "internal_audits:finding-nc": route("finding-nc", progress, finding.pk),
        "internal_audits:finding-capa": route("finding-capa", progress, finding.pk),
        "internal_audits:finding-close": route("finding-close", reported, closing.pk),
        "internal_audits:examined-add": route("examined-add", progress),
        "internal_audits:examined-record": route("examined-record", progress),
        "internal_audits:examined-remove": route("examined-remove", progress, examined.pk),
        "internal_audits:files-add": route("files-add", progress),
        "internal_audits:file-withdraw": route("file-withdraw", progress, audit_file.pk),
        "internal_audits:report-prepare": route("report-prepare", progress),
        "internal_audits:report": route("report", progress),
        "internal_audits:acknowledge": route("acknowledge", reported),
        "internal_audits:programme-create": reverse("internal_audits:programme-create"),
        "internal_audits:programme-edit": reverse(
            "internal_audits:programme-edit", args=[programme.pk]
        ),
        "internal_audits:programme-item-add": reverse(
            "internal_audits:programme-item-add", args=[programme.pk]
        ),
        "internal_audits:programme-item-edit": reverse(
            "internal_audits:programme-item-edit", args=[programme.pk, programme_item.pk]
        ),
        "internal_audits:programme-item-remove": reverse(
            "internal_audits:programme-item-remove", args=[programme.pk, programme_item.pk]
        ),
        "internal_audits:programme-approve": reverse(
            "internal_audits:programme-approve", args=[programme.pk]
        ),
    }


def assistant_surfaces():
    """A synthetic registration and live grant without an external client or any tokens."""
    from datetime import timedelta

    from django.utils import timezone

    from accounts.models import User
    from assistants.models import Client, Connection

    admin = User.objects.get(username="demo_admin")
    client = Client.objects.create(
        name="Example reader",
        client_id="surface-reader",
        redirect_uris=["https://reader.example/finish"],
        changed_by=admin,
    )
    connection = Connection.objects.create(
        user=admin,
        client_name=client.name,
        client_id=client.client_id,
        registration=client,
        redirect_uri=client.redirect_uris[0],
        resource="https://lab.example/mcp",
        expires_at=timezone.now() + timedelta(days=30),
    )
    return {
        "assistants:edit": reverse("assistants:edit"),
        "assistants:client-add": reverse("assistants:client-add"),
        "assistants:client-edit": reverse("assistants:client-edit", args=[client.pk]),
        "assistants:end": reverse("assistants:end", args=[connection.pk]),
    }


def ticket_setup_surfaces() -> dict[str, dict[str, str]]:
    """Administrators manage the lists. Client services edits the seeded tickets."""
    from desk.problem_reasons.models import ProblemReason
    from desk.reply_templates.models import ReplyTemplate
    from desk.tagging.models import TicketTag

    tag = TicketTag.objects.get(name="Delivery issue")
    reason = ProblemReason.objects.get(name="Missing provider information")
    template = ReplyTemplate.objects.get(name="Confirm receipt")
    return {
        "demo_admin": {
            "ticket_tags:create": reverse("ticket_tags:create"),
            "ticket_tags:edit": reverse("ticket_tags:edit", args=[tag.pk]),
            "ticket_tags:retire": reverse("ticket_tags:retire", args=[tag.pk]),
            "problem_reasons:create": reverse("problem_reasons:create"),
            "problem_reasons:edit": reverse("problem_reasons:edit", args=[reason.pk]),
            "problem_reasons:retire": reverse("problem_reasons:retire", args=[reason.pk]),
            "reply_templates:create": reverse("reply_templates:create"),
            "reply_templates:edit": reverse("reply_templates:edit", args=[template.pk]),
            "reply_templates:retire": reverse("reply_templates:retire", args=[template.pk]),
        },
        "demo_client_services": {
            "desk:request-tags": reverse(
                "desk:request-tags", args=[tag.assignments.get().ticket_id]
            ),
            "desk:request-problem-reason": reverse(
                "desk:request-problem-reason", args=[reason.tickets.get().pk]
            ),
        },
    }


def competence_surfaces() -> dict[str, str]:
    """Keep the seeded authorization active for withdrawal and regrant a separate one."""
    from accounts.models import User
    from documents.services import laboratory_today
    from training.competence import services
    from training.competence.models import AssessmentRecord, AuthorizationRecord

    supervisor = User.objects.get(username="demo_supervisor")
    agent = User.objects.get(username="demo_client_services")
    assessment = AssessmentRecord.objects.get(person=agent, area="Dispatch desk")
    active = AuthorizationRecord.objects.get(person=agent, task="Dispatch handoff")
    today = laboratory_today()
    temporary = services.grant_authorization(
        actor=supervisor,
        person=agent,
        task="Cover the dispatch desk",
        authorizer="Alex Example",
        granted_on=today,
    )
    services.withdraw_authorization(
        actor=supervisor,
        record_id=temporary.record_id,
        expected_revision=temporary.revision,
        withdrawn_by="Alex Example",
        withdrawn_on=today,
        reason="The temporary shift ended.",
    )
    return {
        "training:competence:record": reverse("training:competence:record"),
        "training:competence:reassess": reverse(
            "training:competence:reassess", args=[assessment.pk]
        ),
        "training:competence:correct": reverse("training:competence:correct", args=[assessment.pk]),
        "training:competence:void": reverse("training:competence:void", args=[assessment.pk]),
        "training:competence:grant": reverse("training:competence:grant"),
        "training:competence:regrant": reverse(
            "training:competence:regrant", args=[temporary.record_id]
        ),
        "training:competence:withdraw": reverse("training:competence:withdraw", args=[active.pk]),
    }


def form_examples(settings, monkeypatch) -> dict[str, dict[str, str]]:
    """Build one actionable example per form, grouped by username, on a fresh demo fixture."""
    from accounts.models import User
    from client_notices.models import Notice
    from clients.models import Client, ClientContact
    from core.announcements import save_announcement
    from core.change_reasons import save_reason
    from core.models import Announcement, LabCertificate
    from desk.models import ServiceRequest
    from desk.selectors import staff_requests
    from inventory.models import Lot

    client = Client.objects.get(name="Example Family Clinic")
    contact = ClientContact.objects.filter(client=client).first()
    announcement, _changed = save_announcement(
        actor=User.objects.get(username="demo_admin"),
        instance=Announcement(title="E2E surface notice", body="Synthetic.", show_to_staff=True),
    )
    wording = save_reason(
        actor=User.objects.get(username="demo_admin"), text="Clarified the assigned responsibility."
    )
    certificate = LabCertificate.objects.first()
    laboratory_id = certificate.laboratory_id
    replacement_order = ServiceRequest.objects.get(subject="Wrong form in the requisition pads")
    desk_request, complaint, review_target, reply, saved_view, team = _desk_records(client)
    from work_time import services as work_time

    desk_request.refresh_from_db()
    time_row = work_time.record(
        actor=User.objects.get(username="demo_admin"),
        ticket=desk_request,
        expected_revision=desk_request.revision,
        worked_on=work_time.today(desk_request),
        minutes=5,
    )
    desk_request.refresh_from_db()
    site = client.sites.first()
    portal_account = User.objects.get(username="demo_client")
    pending = Notice.objects.get().recipients.get(user=portal_account)
    # Emergency access needs the capability, which the demonstration gives client services, on a
    # ticket that holds patient information hidden from them.
    emergency_ticket = hidden_patient_row().filled_form.request_id
    # Opening a restricted ticket with it: one in a restricted category client services cannot read.
    restricted_ticket = (
        ServiceRequest.objects.filter(category__is_restricted=True)
        .exclude(pk__in=staff_requests(User.objects.get(username="demo_client_services")))
        .order_by("pk")
        .values_list("pk", flat=True)
        .first()
    )
    from retention.services import change_hold

    retention_admin = User.objects.get(username="demo_admin")
    held_ticket = staff_requests(retention_admin).exclude(pk=desk_request.pk).order_by("pk").first()
    change_hold(
        actor=retention_admin,
        source="tickets",
        record_id=str(held_ticket.pk),
        held=True,
        expected_revision=0,
        reason="Keep this ticket for a review.",
    )
    paths = {
        "retention:period": reverse("retention:period", args=["tickets"]),
        "retention:hold": reverse("retention:hold", args=["tickets", desk_request.pk]),
        "retention:release": reverse("retention:release", args=["tickets", held_ticket.pk]),
        "client_notices:create": reverse("client_notices:create"),
        "client_notices:withdraw": reverse("client_notices:withdraw", args=[pending.notice_id]),
        "client_notices:follow-up": reverse("client_notices:follow-up", args=[pending.pk]),
        "clients:client-create": reverse("clients:client-create"),
        "clients:client-edit": reverse("clients:client-edit", args=[client.pk]),
        "clients:contact-create": reverse("clients:contact-create", args=[client.pk]),
        "clients:contact-edit": reverse("clients:contact-edit", args=[client.pk, contact.pk]),
        "clients:site-create": reverse("clients:site-create", args=[client.pk]),
        "clients:site-edit": reverse("clients:site-edit", args=[client.pk, site.pk]),
        "clients:portal-access-edit": reverse(
            "clients:portal-access-edit", args=[client.pk, portal_account.pk]
        ),
        "announcement-create": reverse("announcement-create"),
        "announcement-edit": reverse("announcement-edit", args=[announcement.pk]),
        "lab-profile-edit": reverse("lab-profile-edit", args=[laboratory_id]),
        "lab-logo-edit": reverse("lab-logo-edit", args=[laboratory_id]),
        "lab-certificate-create": reverse("lab-certificate-create", args=[laboratory_id]),
        "lab-certificate-edit": reverse(
            "lab-certificate-edit", args=[laboratory_id, certificate.pk]
        ),
        "lab-certificate-remove": reverse(
            "lab-certificate-remove", args=[laboratory_id, certificate.pk]
        ),
        "jobs:settings-edit": reverse("jobs:settings-edit"),
        "desk:rating-settings": reverse("desk:rating-settings"),
        "dashboard-settings": reverse("dashboard-settings"),
        "menu-defaults": reverse("menu-defaults"),
        "lab-contact-edit": reverse("lab-contact-edit", args=[laboratory_id, "privacy"]),
        "session-limits-edit": reverse("session-limits-edit", args=["portal"]),
        "second-factor-edit": reverse("second-factor-edit"),
        "signing-policy-edit": reverse("signing-policy-edit"),
        "change-reason-create": reverse("change-reason-create"),
        "change-reason-edit": reverse("change-reason-edit", args=[wording.pk]),
        "reveal-confirmation-edit": reverse("reveal-confirmation-edit"),
        # Request desk
        "desk:request-create": reverse("desk:request-create"),
        "desk:request-assign": reverse("desk:request-assign", args=[desk_request.pk]),
        "desk:request-status": reverse("desk:request-status", args=[desk_request.pk]),
        "desk:request-duplicate": reverse("desk:request-duplicate", args=[desk_request.pk]),
        "desk:request-fulfilment": reverse("desk:request-fulfilment", args=[replacement_order.pk]),
        "work_time:add": reverse("work_time:add", args=[desk_request.pk]),
        "work_time:correct": reverse("work_time:correct", args=[desk_request.pk, time_row.pk]),
        "work_time:settings": reverse("work_time:settings"),
        "desk:request-emergency": reverse("desk:request-emergency", args=[emergency_ticket]),
        "desk:request-emergency-open": reverse(
            "desk:request-emergency-open", args=[restricted_ticket]
        ),
        "desk:request-properties": reverse("desk:request-properties", args=[desk_request.pk]),
        "desk:complaint-mark": reverse("desk:complaint-mark", args=[desk_request.pk]),
        "desk:complaint-decision": reverse("desk:complaint-decision", args=[complaint.pk]),
        "desk:complaint-record": reverse("desk:complaint-record", args=[complaint.pk]),
        "desk:complaint-review": reverse("desk:complaint-review", args=[review_target.pk]),
        "desk:entry-withdraw": reverse("desk:entry-withdraw", args=[reply.request_id, reply.pk]),
        "desk:view-create": reverse("desk:view-create"),
        "desk:view-edit": reverse("desk:view-edit", args=[saved_view.pk]),
        "teams:team-create": reverse("teams:team-create"),
        "teams:team-edit": reverse("teams:team-edit", args=[team.pk]),
        **setup_and_link_surfaces(client, settings),
        **routing_surfaces(desk_request, team),
        **nonconformance_surfaces(),
        **capa_surfaces(),
        **audit_review_surfaces(),
        **assistant_surfaces(),
        **documents_surfaces(),
        **training_surfaces(),
        **internal_audit_surfaces(),
        **external_assessment_surfaces(),
    }
    # The supervisor reviews access and audit records and leads the demonstration audits.
    # The administrator issues the report and the named account manager acknowledges it.
    manager = {"internal_audits:acknowledge": paths.pop("internal_audits:acknowledge")}
    supervisor = {
        name: paths.pop(name)
        for name in list(paths)
        if name.startswith(("audit_review:", "access_review:", "internal_audits:"))
        and name != "internal_audits:report"
    }
    supervisor.update(competence_surfaces())
    # Client services has emergency access and the assignment to read the privacy policy.
    agent = {
        name: paths.pop(name)
        for name in (
            "desk:request-emergency",
            "desk:request-emergency-open",
            "documents:acknowledge",
        )
    }
    approver = {
        name: paths.pop(name)
        for name in (
            "documents:version-approve",
            "documents:version-review",
            "documents:version-return",
        )
    }
    by_role = {
        "demo_admin": paths,
        "demo_client_services": agent,
        "demo_supervisor": supervisor,
        "demo_account_manager": manager,
        "demo_technical": approver,
        "demo_client": {},
    }
    lot = Lot.objects.get(number="GL-042")
    supervisor.update(
        {
            "inventory:create": reverse("inventory:create"),
            "inventory:edit-item": reverse("inventory:edit-item", args=[lot.item_id]),
            "inventory:edit-lot": reverse("inventory:edit-lot", args=[lot.pk]),
            "inventory:receive-lot": reverse("inventory:receive-lot", args=[lot.item_id]),
            **{
                route: reverse(route, args=[lot.pk])
                for route in ("inventory:receive", "inventory:issue", "inventory:recount")
            },
        }
    )
    for examples in (
        ticket_setup_surfaces(),
        labeval_surfaces(),
        mail_surfaces(settings, monkeypatch),
        approval_surfaces(),
        proficiency_surfaces(),
        indicator_surfaces(),
        management_surfaces(),
        change_surfaces(),
        checklist_surfaces(),
        pickup_surfaces(),
        agreement_surfaces(),
        continuity_surfaces(),
        equipment_surfaces(),
        personnel_surfaces(),
        declaration_surfaces(),
        privacy_surfaces(),
        disclosure_surfaces(),
        incident_surfaces(),
    ):
        for username, routes in examples.items():
            by_role[username].update(routes)

    covered = set().union(*by_role.values())
    assert covered == set(FORM_SURFACES), "A form route was added or removed: update this test."
    return by_role


def test_every_form_surface_opens_as_a_dialog_and_cancel_leaves_it(
    page: Page, demo, settings, monkeypatch
):
    dialog = page.locator("#vr-form-dialog")
    for username, surfaces in form_examples(settings, monkeypatch).items():
        sign_in(page, username, demo.password)
        for name, path in surfaces.items():
            page.goto(path)
            expect(dialog, name).to_be_visible()
            expect(dialog.get_by_role("heading", level=1), name).to_have_count(1)
            dialog.get_by_role("link", name="Cancel", exact=True).click()
            expect(dialog, name).to_be_hidden()
            expect(page, name).not_to_have_url(re.compile(re.escape(path) + r"$"))
        page.wait_for_load_state("networkidle")
        page.context.clear_cookies()
    assert page.console_errors == []
