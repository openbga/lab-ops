"""Audit programme pages and the choices a laboratory makes in the browser."""

import re
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, native_select, sign_in
from playwright.sync_api import expect
from test_audit_programme import current, user, written_programme
from test_review_audits_round1_browser import show_help

from internal_audits import programme_services as ps
from internal_audits.models import Audit, AuditStatus, Programme

pytestmark = pytest.mark.django_db(transaction=True)


def url(route, *ids):
    return reverse(f"internal_audits:{route}", args=ids)


def test_programme_and_audit_routes_fit_and_open_their_help(page, demo, view):
    programme = written_programme(approved=True)
    item = programme.items.get(number=1)
    audit = Audit.objects.get(status=AuditStatus.PLANNED)
    actor = user("demo_supervisor")
    ps.remove_item(
        actor=actor,
        programme=programme,
        expected_revision=programme.revision,
        item=programme.items.get(number=2),
        reason="Reassigned to a different programme.",
    )
    sign_in(page, actor.username, demo.password)
    routes = [
        ("programme-list", (), ""),
        ("programme-create", (), "Write programme"),
        ("programme-detail", (programme.pk,), ""),
        ("programme-edit", (programme.pk,), "Save programme"),
        ("programme-item-add", (programme.pk,), "Add item"),
        ("programme-item-edit", (programme.pk, item.pk), "Save item"),
        ("programme-item-remove", (programme.pk, item.pk), "Remove item"),
        ("programme-approve", (programme.pk,), "Approve programme"),
        ("programme-revision", (programme.pk, 1), ""),
        ("list", (), ""),
        ("create", (), "Plan audit"),
        ("plan", (audit.pk,), "Save plan"),
        ("detail", (audit.pk,), ""),
    ]
    for route, ids, button in routes:
        response = page.goto(url(route, *ids))
        assert response.status == 200, route
        expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
        if button:
            dialog = page.locator("#vr-form-dialog")
            expect(dialog).to_be_visible()
            submit = dialog.get_by_role("button", name=button, exact=True)
            expect(submit).to_be_enabled()
            submit.scroll_into_view_if_needed()
            bounds = submit.bounding_box()
            assert 0 <= bounds["x"] < bounds["x"] + bounds["width"] <= view.viewport["width"] + 1
        assert page.evaluate("document.scrollingElement.scrollWidth") <= view.viewport["width"], (
            route
        )
        panel = show_help(page, route)
        expect(panel).to_be_visible()
        panel.get_by_role("button", name="Close documentation").click()
        expect(panel).to_be_hidden()
    assert not page.console_errors


def test_new_item_requires_the_laboratory_to_choose_a_frequency(page, demo):
    programme = Programme.objects.get()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(url("programme-detail", programme.pk))
    page.get_by_role("link", name="Add an item", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    area = "Records prepared for review"
    field(dialog, "Area").fill(area)
    field(dialog, "Reason for the frequency").fill("The local policy follows the review cycle.")
    frequency = native_select(field(dialog, "Audits in the period"))
    initial = frequency.input_value()
    action = url("programme-item-add", programme.pk)
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(action)):
        dialog.get_by_role("button", name="Add item", exact=True).click()
    stored = list(programme.items.filter(area=area).values_list("audits_due", flat=True))
    assert (initial, stored) == ("", []), f"untouched frequency {initial!r}, saved {stored}"


@pytest.mark.parametrize("period_ended", [False, True], ids=["removed-item", "ended-period"])
def test_signing_instructions_only_promise_planning_from_eligible_items(page, demo, period_ended):
    actor = user("demo_supervisor")
    programme = written_programme()
    items = list(programme.items.order_by("number"))
    if period_ended:
        programme = ps.update_programme(
            actor=actor,
            programme=programme,
            expected_revision=programme.revision,
            title=programme.title,
            period_from=programme.period_from,
            period_to=timezone.localdate() - timedelta(days=1),
            approach=programme.approach,
            reason="Align the programme with the new scope.",
        )
    else:
        ps.remove_item(
            actor=actor,
            programme=programme,
            expected_revision=programme.revision,
            item=items[1],
            reason="The programme no longer covers this area.",
        )

    sign_in(page, actor.username, demo.password)
    page.goto(url("programme-approve", programme.pk))
    dialog = page.locator("#vr-form-dialog")
    preview = dialog.get_by_role("group", name="What you sign")
    expect(preview).to_contain_text(items[1].area)
    instructions = dialog.get_by_role("group", name="Approval", exact=True).inner_text()
    field(dialog, "Your username").fill("demo_supervisor")
    field(dialog, "Your password").fill(demo.password)
    field(dialog, "Reason").fill("The planned coverage is sufficient.")
    dialog.get_by_role("button", name="Approve programme", exact=True).click()
    expect(page.get_by_text("Programme approved.", exact=True)).to_be_visible()
    page.goto(url("create"))
    form = page.locator("#vr-form-dialog")
    expect(form).to_be_visible()
    for item in items:
        box = form.get_by_role(
            "checkbox", name=re.compile(rf"^{programme.number} item {item.number}:")
        )
        expected_count = int(not period_ended and item == items[0])
        expect(box).to_have_count(expected_count)
    assert "Audits can then be planned from every item shown." not in instructions


def test_an_approved_revision_is_reachable_as_a_phone_touch_target(page, demo):
    page.set_viewport_size({"width": 390, "height": 844})
    programme = Programme.objects.get()
    sign_in(page, "demo_client_services", demo.password)
    page.goto(url("programme-detail", programme.pk))
    revision = page.get_by_role("link", name="Revision 1", exact=True)
    revision.scroll_into_view_if_needed()
    bounds = revision.bounding_box()
    assert min(bounds["width"], bounds["height"]) >= 44, bounds


def test_valid_unbroken_programme_title_fits_its_record_and_forms_on_a_phone(page, demo):
    page.set_viewport_size({"width": 390, "height": 844})
    programme = written_programme(approved=True)
    actor = user("demo_supervisor")
    long_title = "R" * 160
    ps.update_programme(
        actor=actor,
        programme=programme,
        expected_revision=programme.revision,
        title=long_title,
        period_from=programme.period_from,
        period_to=programme.period_to,
        approach=programme.approach,
        reason="Use the laboratory's reference.",
    )
    sign_in(page, actor.username, demo.password)
    overflowing = []
    for route in ("programme-detail", "programme-edit", "programme-item-add"):
        page.goto(url(route, programme.pk))
        if route == "programme-detail":
            surface = page.get_by_role("heading", level=1)
        else:
            surface = page.locator("#vr-form-dialog .vr-form-note").filter(has_text=long_title)
        expect(surface).to_be_visible()
        overflow = surface.evaluate("el => el.scrollWidth - el.clientWidth")
        if overflow > 1:
            overflowing.append((route, overflow))
    assert not overflowing, f"Programme title extends past its container (px): {overflowing}"


def test_approval_help_distinguishes_an_unchanged_approved_programme(page, demo):
    programme = written_programme()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(url("programme-approve", programme.pk))
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    panel = show_help(page, "programme-approve")
    panel.locator("summary").get_by_text("Access", exact=True).click()
    access = panel.inner_text()
    panel.get_by_role("button", name="Close documentation").click()
    field(dialog, "Your username").fill("demo_supervisor")
    field(dialog, "Your password").fill(demo.password)
    field(dialog, "Reason").fill("The planned coverage is sufficient.")
    dialog.get_by_role("button", name="Approve programme", exact=True).click()
    expect(page.get_by_text("Programme approved.", exact=True)).to_be_visible()
    offered = page.get_by_role("button", name="Approve programme", exact=True)
    if "When the programme cannot be approved now, the button is shown disabled" in access:
        assert offered.count() == 1, (
            "Help promises a disabled button; the approved programme has none."
        )


def test_approved_programme_edit_keeps_input_and_focuses_the_missing_reason(page, demo):
    programme = written_programme(approved=True)
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(url("programme-edit", programme.pk))
    dialog = page.locator("#vr-form-dialog")
    title = "Annual cycle for document review"
    field(dialog, "Title").fill(title)
    dialog.get_by_role("button", name="Save programme", exact=True).click()
    expect(dialog.get_by_role("alert")).to_be_visible()
    expect(field(dialog, "Title")).to_have_value(title)
    expect(field(dialog, "Reason")).to_be_focused()
    assert current(programme).title == programme.title


def test_programme_item_with_three_actions_has_a_row_actions_menu(page, demo):
    programme = written_programme(approved=True)
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(url("programme-detail", programme.pk))
    row = page.locator("#item-1")
    menu = row.get_by_role("button", name=re.compile(r"actions", re.I))
    visible_actions = row.get_by_role("link").all_inner_texts()
    assert menu.count() == 1, f"Row links shown individually: {visible_actions}"
    menu.click()
    for name in ("Plan an audit", "Edit", "Remove"):
        expect(row.get_by_role("link", name=re.compile(name))).to_be_visible()
