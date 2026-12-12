"""A change proposal, its signed approval and its closing evidence in the browser."""

import re
from pathlib import Path

import pytest
from change_dialogs import change_surfaces
from django.urls import resolve, reverse
from helpers import field, pick, sign_out
from playwright.sync_api import Page, expect
from signing_helpers import fill_signature
from test_documentation import help_article, open_help

from accounts.models import User
from core import signoffs
from core.lookups import staff_label
from core.models import RecordRevision, SignOff
from documents.changes.models import ChangeRecord, ChangeState
from documents.selectors import in_effect
from documents.services import laboratory_today
from training.models import TrainingRevision

pytestmark = pytest.mark.django_db(transaction=True)

TITLE = "Cover late service desk callbacks"
UPDATED_TITLE = "Cover late service desk callbacks on Fridays"
DESCRIPTION = "Move the last Friday callback to the evening dispatch queue."
RATIONALE = "Keep the service desk callback queue covered through handoff."
IMPACT = "The evening dispatcher takes the last callback from the shared queue."
JUSTIFICATION = "The afternoon dispatcher is assigned to the reception desk on Fridays."
SCOPE = "Friday callbacks assigned to the service desk only."
EDIT_REASON = "Identify the day and queue covered by the temporary change."
APPROVAL_REASON = "The Friday queue can be staffed with this handoff."
TRAINING_TOPIC = "Privacy at the service desk"
COMPLETION = "The evening dispatcher tested the Friday handoff and can open the queue."


def _check_layout(page, theme):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
    overflow = page.locator(
        "html, main .vr-table-wrap:visible, .modal.show .modal-body"
    ).evaluate_all(
        """elements => elements.filter(el => el.scrollWidth > el.clientWidth + 1)
            .map(el => [el.querySelector('table')?.getAttribute('aria-label') || el.className,
                el.scrollWidth, el.clientWidth])"""
    )
    assert not overflow, f"Overflow at {page.viewport_size['width']}px in {theme}: {overflow}"


def _capture(page, pytestconfig, name, theme, *, dialog=False):
    _check_layout(page, theme)
    output = pytestconfig.getoption("--screenshots-dir")
    if not output or theme != "light":
        return
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    original = page.viewport_size
    try:
        for scheme in ("light", "dark"):
            page.emulate_media(color_scheme=scheme)
            for width in (360, 430, 1280):
                page.set_viewport_size({"width": width, "height": 900})
                _check_layout(page, scheme)
                page.screenshot(path=output / f"{name}-{width}-{scheme}.png", full_page=not dialog)
    finally:
        page.set_viewport_size(original)
        page.emulate_media(color_scheme=theme)


def _open_dialog(page, action):
    page.get_by_role("link", name=action, exact=True).press("Enter")
    dialog = page.get_by_role("dialog", name=action, exact=True)
    expect(dialog.get_by_role("button", name="Close form", exact=True)).to_be_enabled()
    return dialog


def _submit(dialog, name):
    dialog.get_by_role("button", name=name, exact=True).press("Enter")


def _state(page, label):
    expect(page.locator(".vr-page-meta").get_by_text(label, exact=True)).to_be_visible()


@pytest.mark.parametrize(("width", "theme"), [(1280, "light"), (390, "dark")])
def test_change_proposal_approval_and_closing(
    page: Page, sign_in_as, demo, pytestconfig, width, theme
):
    page.set_viewport_size({"width": width, "height": 900})
    page.emulate_media(color_scheme=theme)
    today = laboratory_today()
    supervisor = User.objects.get(username="demo_supervisor")
    admin = User.objects.get(username="demo_admin")
    version = in_effect(today).select_related("document").get(document__number="POL-PRIV-001")
    document = version.document
    session = TrainingRevision.objects.get(topic=TRAINING_TOPIC)
    session_option = (
        f"{session.completed_on} · {session.topic} · {session.trainer}"
        f" · Training record {session.record_id}, revision {session.number}"
    )
    record_heading = page.get_by_role("heading", level=1)
    main = page.get_by_role("main")
    account_menu = r"^(Demo |Account$)"

    sign_in_as("admin")
    nav = page.locator("#vr-nav")
    if width < 576:
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu", exact=True
        ).press("Enter")
        expect(nav).to_be_focused()
    nav.get_by_role("list", name="Quality").get_by_role(
        "link", name="Change control", exact=True
    ).press("Enter")
    expect(record_heading).to_have_text("Change control")
    _capture(page, pytestconfig, "register", theme)
    if theme == "light":
        open_help(page)
        article = help_article(page)
        expect(article).to_have_attribute("data-vr-documentation-id", "documents-changes-list")
        expect(article.get_by_role("heading", name="Find a change", exact=True)).to_be_visible()
        page.get_by_role("button", name="Close documentation").press("Enter")

    draft = _open_dialog(page, "New change")
    expect(field(draft, "Title")).to_be_focused()
    _capture(page, pytestconfig, "new-change", theme, dialog=True)
    field(draft, "Title").fill(TITLE)
    field(draft, "Reason for change").fill(RATIONALE)
    field(draft, "Impact").fill(IMPACT)
    field(draft, "Effective date").fill(today.isoformat())
    pick(field(draft, "Approver"), label=staff_label(supervisor))
    pick(field(draft, "Affected documents"), label=f"{document.number} · {document.title}")
    field(draft, "Training topics").fill(TRAINING_TOPIC)
    _submit(draft, "Save draft")
    expect(field(draft, "Description")).to_have_attribute("aria-invalid", "true")
    expect(field(draft, "Description")).to_be_focused()
    expect(field(draft, "Title")).to_have_value(TITLE)
    expect(field(draft, "Training topics")).to_have_value(TRAINING_TOPIC)
    field(draft, "Description").fill(DESCRIPTION)
    _submit(draft, "Save draft")
    expect(draft).to_be_hidden()
    change = ChangeRecord.objects.get(plans__title=TITLE)
    detail_url = reverse("documents:changes:detail", args=[change.pk])
    expect(record_heading).to_have_text(change.number)
    _state(page, "Draft")
    _capture(page, pytestconfig, "draft", theme)

    withdraw = _open_dialog(page, "Withdraw change")
    _capture(page, pytestconfig, "withdraw-change", theme, dialog=True)
    withdraw.get_by_role("link", name="Cancel", exact=True).press("Escape")
    expect(withdraw).to_be_hidden()
    expect(page.get_by_role("link", name="Withdraw change", exact=True)).to_be_focused()

    edit = _open_dialog(page, "Edit draft")
    expect(field(edit, "Title")).to_have_value(TITLE)
    field(edit, "Title").fill(UPDATED_TITLE)
    field(edit, "Planned deviation").check()
    field(edit, "Justification").fill(JUSTIFICATION)
    field(edit, "Scope limit").fill(SCOPE)
    _capture(page, pytestconfig, "edit-draft", theme, dialog=True)
    field(edit, "Reason").fill(EDIT_REASON)
    _submit(edit, "Save draft")
    expect(edit).to_be_hidden()
    expect(main.get_by_text(UPDATED_TITLE, exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Approve change", exact=True)).to_have_count(0)
    assert page.request.get(reverse("documents:changes:approve", args=[change.pk])).status == 403
    assert not SignOff.objects.filter(kind="change_approval", record_id=change.pk).exists()

    sign_out(page, who=account_menu)
    sign_in_as("supervisor")
    page.goto(reverse("documents:changes:list"))
    main.get_by_role("link", name=change.number, exact=True).press("Enter")
    approval = _open_dialog(page, "Approve change")
    expect(approval.get_by_role("heading", name="Approve change", exact=True)).to_be_focused()
    facts = approval.get_by_role("group", name="What you sign", exact=True)
    boundary = approval.get_by_role("group", name="Changes since the last signature", exact=True)
    expect(boundary.get_by_text(EDIT_REASON, exact=True)).to_be_visible()
    for fact in (
        UPDATED_TITLE,
        DESCRIPTION,
        RATIONALE,
        IMPACT,
        JUSTIFICATION,
        SCOPE,
        TRAINING_TOPIC,
        today.isoformat(),
        f"{document.number} · {document.title}",
    ):
        expect(facts.get_by_text(fact, exact=True)).to_be_visible()
    _capture(page, pytestconfig, "approve-change", theme, dialog=True)

    # Signing checks the username again in the named approver's session.
    field(approval, "Reason").fill(APPROVAL_REASON)
    fill_signature(approval, admin.username, demo.password)
    _submit(approval, "Approve and sign")
    expect(approval.get_by_text("Enter your current username.", exact=True)).to_be_visible()
    expect(approval.locator('[name="confirm_username"]').first).to_be_focused()
    expect(approval.locator('[name="confirm_password"]').first).to_have_value("")
    expect(field(approval, "Reason")).to_have_value(APPROVAL_REASON)
    assert not SignOff.objects.filter(kind="change_approval", record_id=change.pk).exists()

    fill_signature(approval, supervisor.username, demo.password)
    _submit(approval, "Approve and sign")
    expect(approval).to_be_hidden()
    _state(page, "Approved")
    change.refresh_from_db()
    receipt = change.approval
    assert receipt is not None and signoffs.intact(receipt)
    assert receipt.signer_username == supervisor.username
    assert receipt.origin == "web" and receipt.factors == ["username", "password"]
    assert signoffs.signed(receipt)["record"] == {
        "number": change.number,
        "plan_number": 2,
        "title": UPDATED_TITLE,
        "description": DESCRIPTION,
        "rationale": RATIONALE,
        "impact": IMPACT,
        "approver_id": supervisor.pk,
        "effective_on": today.isoformat(),
        "deviation": True,
        "justification": JUSTIFICATION,
        "scope_limit": SCOPE,
        "ends_on": None,
        "documents": [{"number": document.number, "title": document.title}],
        "training_topics": [TRAINING_TOPIC],
    }
    history = RecordRevision.objects.filter(family="change_control", record_id=change.pk)
    signed_revision = history.get(signature_ids=[receipt.pk])
    assert signed_revision.reason == APPROVAL_REASON
    assert history.get(number=2).reason == EDIT_REASON
    expect(main.get_by_text("Sign-off checksum (SHA-256)", exact=True)).to_be_visible()
    expect(main.get_by_text(receipt.checksum, exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Edit draft", exact=True)).to_have_count(0)
    _capture(page, pytestconfig, "approved", theme)

    sign_out(page, who=account_menu)
    sign_in_as("admin")
    page.goto(detail_url)
    close = _open_dialog(page, "Close change")
    expect(close.get_by_role("heading", name="Close change", exact=True)).to_be_focused()
    expect(close.get_by_text(document.number, exact=False).first).to_be_visible()
    expect(close.get_by_text(f"Version {version.label}", exact=False).first).to_be_visible()
    _capture(page, pytestconfig, "close-change", theme, dialog=True)
    pick(field(close, TRAINING_TOPIC), label=session_option)
    field(close, "Completion note").fill(COMPLETION)
    _submit(close, "Close change")
    expect(close).to_be_hidden()
    _state(page, "Closed")
    closure = main.get_by_role("region", name="Closure", exact=True)
    expect(closure.get_by_text(COMPLETION, exact=True)).to_be_visible()
    evidence = main.get_by_role("region", name="Work before closure", exact=True)
    expect(evidence.get_by_role("link", name=session_option, exact=True)).to_have_attribute(
        "href", reverse("training:detail", args=[session.record_id])
    )
    expect(evidence).to_contain_text(f"Version {version.label} at closure")
    expect(main.get_by_text(receipt.checksum, exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Close change", exact=True)).to_have_count(0)
    _capture(page, pytestconfig, "closed", theme)

    change.refresh_from_db()
    assert change.state == ChangeState.CLOSED
    assert change.closed_by == admin and change.approval_id == receipt.pk
    original, final = change.plans.order_by("number")
    assert original.title == TITLE and not original.deviation
    assert original.documents.get().version_id is None
    assert original.training.get().evidence_id is None
    assert final.documents.get().version_id == version.pk
    assert final.training.get().evidence_id == session.pk

    main.get_by_role("link", name="Record history", exact=True).press("Enter")
    expect(record_heading).to_have_text("Record history")
    signatures = main.get_by_role("region", name="Signatures", exact=True)
    expect(signatures.get_by_text(receipt.checksum, exact=True)).to_be_visible()
    expect(signatures.get_by_text("Verified", exact=False)).to_be_visible()
    expect(main.get_by_role("region", name="History", exact=True)).to_contain_text(EDIT_REASON)

    if theme == "light":
        path = change_surfaces()["demo_supervisor"]["documents:changes:from-action"]
        origin_route = resolve(path).kwargs
        parent = reverse("nonconformance:capa-detail", args=[origin_route["capa_id"]])
        associated = ChangeRecord.objects.filter(origin_id=origin_route["action_id"])
        before = associated.count()
        page.goto(path)
        origin = page.get_by_role("dialog", name="Open change record", exact=True)
        expect(origin).to_be_visible()
        _capture(page, pytestconfig, "from-capa-action", theme, dialog=True)
        origin.get_by_role("link", name="Cancel", exact=True).press("Enter")
        expect(page).to_have_url(re.compile(re.escape(parent) + "$"))
        assert associated.count() == before
    assert not page.console_errors
