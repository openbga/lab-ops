"""Independent browser checks for the signed closing and its retained disclosure."""

from datetime import datetime, timedelta

import pytest
from conftest import NARROW
from django.utils import timezone
from helpers import contrast_failures, field, sign_in, theme_samples
from playwright.sync_api import expect
from signing_helpers import fill_signature
from test_capa import dialog_of
from test_phone_layout import check
from test_signed_closing import ready_capa as ready_capa
from test_signed_closing import ready_nc as ready_nc

from accounts.models import User
from core import signoffs
from core.models import SignOff
from nonconformance import capa_services, services
from nonconformance.models import CapaClosing, NonconformanceClosing, PlanApproval

pytestmark = pytest.mark.django_db(transaction=True)

FIRST_NOTE = "Synthetic first closing after review."
SECOND_NOTE = "Synthetic second closing after a new review."


def overview(page):
    return page.get_by_role("region", name="Closing", exact=True)


def panel_disclosure(panel, number):
    section = panel.locator(f'section[aria-labelledby="closing-{number}"]')
    section.locator("summary").click()
    details = section.locator("details")
    expect(details).to_have_attribute("open", "")
    return details


def sign(form, note, password):
    field(form, "Closing note").fill(note)
    fill_signature(form, "demo_supervisor", password)
    form.get_by_role("button", name="Sign and close", exact=True).click()


def open_full_page(page, url):
    # Let the real theme script run while exercising the unenhanced full-page form.
    # Normally a direct visit is promoted to a form dialog by this one script.
    dialog_script = "**/js/form-dialog*.js"
    page.route(dialog_script, lambda route: route.fulfill(content_type="text/javascript", body=""))
    page.goto(url)
    page.unroute(dialog_script)
    expect(page.get_by_role("dialog")).to_have_count(0)


def restored_for_closing(record, actor, is_capa):
    service = capa_services if is_capa else services
    key = "capa" if is_capa else "nc"
    record.refresh_from_db()
    record = service.reopen(
        actor=actor, **{key: record}, expected_revision=record.revision, reason="Check again."
    )
    record = service.change_status(
        reason="Move to the next stage of the investigation.",
        actor=actor,
        **{key: record},
        expected_revision=record.revision,
        status="effectiveness_check" if is_capa else "verification",
    )
    return service.record_effectiveness(
        actor=User.objects.get(username="demo_admin"),
        **{key: record},
        expected_revision=record.revision,
        result="effective",
        note="Synthetic second check.",
    )


def inspect_layout(page, view, label, problems):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    assert page.viewport_size == view.viewport
    if view.phone:
        check(page, label, problems)
    else:
        width = page.evaluate("document.documentElement.scrollWidth")
        if width > view.viewport["width"]:
            problems.append(f"{label} scrolls to {width}px")
    problems.extend(f"{label}: {item}" for item in contrast_failures(theme_samples(page)))


def check_displayed_times(scope):
    times = scope.locator("time[datetime]").evaluate_all(
        "(elements) => elements.map(el => [el.dateTime, el.innerText.trim()])"
    )
    assert times
    for source, displayed in times:
        moment = datetime.fromisoformat(source)
        assert displayed == timezone.localtime(moment).strftime("%Y-%m-%d %H:%M")


def test_closing_pages_dialogs_and_history_at_both_sizes_and_themes(
    page, view, demo, ready_capa, ready_nc
):
    signer = User.objects.get(username="demo_supervisor")
    sign_in(page, signer.username, demo.password)
    problems = []
    for record, paths, model, label, is_capa in (
        (ready_capa, "capas", CapaClosing, "CAPA", True),
        (ready_nc, "nonconformances", NonconformanceClosing, "nonconformance", False),
    ):
        detail_url = f"/quality/{paths}/{record.pk}/"
        page.goto(detail_url)
        page.get_by_role("link", name=f"Close {label}", exact=True).click()
        dialog = dialog_of(page)
        preview = dialog.get_by_role("group", name="What you sign")
        expect(preview).to_contain_text(record.title)
        check_displayed_times(preview)
        inspect_layout(page, view, f"{label} dialog", problems)
        assert dialog.locator(".modal-body").evaluate("el => el.scrollWidth <= el.clientWidth")
        sign(dialog, FIRST_NOTE, demo.password)
        expect(dialog).to_be_hidden()

        panel = overview(page)
        disclosure = panel_disclosure(panel, 1)
        expect(disclosure).to_contain_text(FIRST_NOTE)
        expect(disclosure).to_contain_text(record.title)
        check_displayed_times(disclosure)
        inspect_layout(page, view, f"{label} single closing", problems)

        restored_for_closing(record, signer, is_capa)
        open_full_page(page, detail_url + "close/")
        main = page.get_by_role("main")
        expect(main.get_by_role("heading", level=1)).to_contain_text(f"Close {label}")
        expect(main.get_by_role("group", name="What you sign")).to_contain_text(
            "Synthetic second check."
        )
        inspect_layout(page, view, f"{label} full page", problems)
        sign(main, SECOND_NOTE, demo.password)
        expect(page).to_have_url(page.url.split(detail_url)[0] + detail_url)

        panel = overview(page)
        assert panel.get_by_role("heading", level=3).all_text_contents() == [
            "Signed closing 2",
            "Signed closing 1, reopened afterwards",
        ]
        for number, note in ((2, SECOND_NOTE), (1, FIRST_NOTE)):
            disclosure = panel_disclosure(panel, number)
            expect(disclosure).to_contain_text(note)
        inspect_layout(page, view, f"{label} multiple closings", problems)

        # A different kind of signature can be pointed to by a closing row. That row
        # must have its own visible warning and omit the unrelated signed record.
        approval = PlanApproval.objects.get(capa=ready_capa)
        model.objects.create(
            **{"capa" if is_capa else "nonconformance": record},
            number=3,
            sign_off_id=approval.sign_off_id,
        )
        page.reload()
        panel = overview(page)
        mismatch = panel.locator('section[aria-labelledby="closing-3"]')
        expect(mismatch.get_by_text("Does not match", exact=True)).to_be_visible()
        expect(mismatch.locator("details")).to_have_count(0)
        expect(panel.locator("details")).to_have_count(2)
        inspect_layout(page, view, f"{label} mismatch", problems)
    assert page.console_errors == []
    assert not problems, "\n".join(problems)


@pytest.fixture
def removed_action(ready_capa):
    """An action that was approved, extended, then withdrawn before the closing."""
    capa = ready_capa
    supervisor = User.objects.get(username="demo_supervisor")
    person = User.objects.get(username="demo_technical")

    admin = User.objects.get(username="demo_admin")

    def change(operation, actor=admin, **values):
        capa.refresh_from_db()
        return operation(actor=actor, capa=capa, expected_revision=capa.revision, **values)

    change(
        capa_services.change_status,
        reason="Move to the next stage of the investigation.",
        status="implementing",
    )
    first_due = timezone.localdate() + timedelta(days=35)
    action = change(
        capa_services.add_action,
        reason="Address the cause found in the review.",
        kind="preventive",
        description="Review the synthetic spare label stock.",
        done_when="The spare label stock register has been reconciled.",
        due_on=first_due,
        owner=person,
    )
    change(capa_services.submit_plan, note="The proposed plan is ready for review.")
    change(
        capa_services.approve_plan,
        reason="The proposed actions address the cause.",
        actor=supervisor,
    )
    request = change(
        capa_services.ask_extension,
        actor=person,
        action=action,
        new_due_on=first_due + timedelta(days=12),
        reason="The replacement is due later.",
    )
    change(
        capa_services.decide_extension,
        note="Allow time to complete the action.",
        extension=request,
        decision="granted",
    )
    change(capa_services.remove_action, action=action, reason="The spare stock was retired.")
    change(capa_services.submit_plan, note="The proposed plan is ready for review.")
    change(
        capa_services.approve_plan,
        reason="The proposed actions address the cause.",
        actor=supervisor,
    )
    change(
        capa_services.change_status,
        reason="Move to the next stage of the investigation.",
        status="effectiveness_check",
    )
    change(capa_services.record_effectiveness, result="effective", note="Check complete.")
    return action


def test_every_signed_field_of_a_removed_action_can_be_read_before_and_after_signing(
    page, demo, ready_capa, removed_action
):
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/quality/capas/{ready_capa.pk}/close/")
    preview = page.get_by_role("group", name="What you sign")
    preview_action = preview.get_by_role("listitem").filter(has_text=removed_action.description)
    expect(preview_action.locator("s")).to_be_visible()
    before = preview_action.inner_text()
    sign(page.get_by_role("main"), FIRST_NOTE, demo.password)
    details = panel_disclosure(overview(page), 1)
    after = details.get_by_role("listitem").filter(has_text=removed_action.description).inner_text()
    closing = CapaClosing.objects.get(capa=ready_capa)
    stored = signoffs.signed(SignOff.objects.get(pk=closing.sign_off_id))["record"]
    item = next(item for item in stored["actions"] if item["id"] == removed_action.pk)
    expected = (
        item["done_when"],
        item["due_on"],
        item["extended"]["first_due_on"],
        "extended 1 time",
    )
    missing = {
        surface: [value for value in expected if value not in text]
        for surface, text in (("preview", before), ("signed record", after))
    }
    assert not any(missing.values()), missing


def test_capa_raised_time_is_readable_if_it_is_part_of_the_signature(page, demo, ready_capa):
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/quality/capas/{ready_capa.pk}/close/")
    preview = page.get_by_role("group", name="What you sign")
    before = preview.locator("dl").first.inner_text()
    sign(page.get_by_role("main"), FIRST_NOTE, demo.password)
    details = panel_disclosure(overview(page), 1)
    after = details.locator("dl").first.inner_text()
    closing = CapaClosing.objects.get(capa=ready_capa)
    stored = signoffs.signed(SignOff.objects.get(pk=closing.sign_off_id))["record"]
    if "raised_at" in stored["capa"]:
        raised = timezone.localtime(datetime.fromisoformat(stored["capa"]["raised_at"]))
        expected = raised.strftime("%Y-%m-%d %H:%M")
        assert expected in before and expected in after, {
            "signed_raised_at": stored["capa"]["raised_at"],
            "preview": before,
            "signed record": after,
        }


def test_long_linked_record_titles_fit_the_phone_in_the_preview_and_saved_closing(
    page, demo, ready_capa, ready_nc
):
    actor = User.objects.get(username="demo_supervisor")
    # An instrument's export identifier used as a nonconformance's title.
    title = "ExampleInstrumentMaintenanceLot" * 4
    linked = services.raise_nonconformance(
        actor=actor,
        owner=actor,
        title=title,
        description="Synthetic maintenance trace.",
        source="internal",
        severity="minor",
    )
    services.add_relation(
        reason="Both incidents concern the same process.",
        actor=actor,
        nc=ready_nc,
        expected_revision=ready_nc.revision,
        other=linked,
        relation="related",
    )
    capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=User.objects.get(username="demo_admin"),
        capa=ready_capa,
        expected_revision=ready_capa.revision,
        nc=linked,
    )
    page.set_viewport_size(NARROW)
    sign_in(page, actor.username, demo.password)
    overflow = {}
    for record, paths, label in (
        (ready_capa, "capas", "CAPA"),
        (ready_nc, "nonconformances", "nonconformance"),
    ):
        url = f"/quality/{paths}/{record.pk}/"
        open_full_page(page, url + "close/")
        expect(page.get_by_role("group", name="What you sign")).to_contain_text(title)
        overflow[f"{label} full page"] = page.evaluate(
            "document.documentElement.scrollWidth - window.innerWidth"
        )
        page.goto(url)
        page.get_by_role("link", name=f"Close {label}", exact=True).click()
        dialog = dialog_of(page)
        preview = dialog.get_by_role("group", name="What you sign")
        expect(preview).to_contain_text(title)
        overflow[f"{label} dialog"] = dialog.locator(".modal-body").evaluate(
            "el => el.scrollWidth - el.clientWidth"
        )
        sign(dialog, FIRST_NOTE, demo.password)
        expect(dialog).to_be_hidden()
        details = panel_disclosure(overview(page), 1)
        expect(details).to_contain_text(title)
        # A card can expand beyond the viewport while its own scrollWidth still equals
        # its clientWidth. Measure the actual signed title against the phone's edge.
        overflow[f"{label} signed title"] = (
            details.get_by_role("listitem")
            .filter(has_text=title)
            .evaluate(
                """(item, title) => {
                const range = document.createRange();
                const nodes = Array.from(item.childNodes);
                const text = nodes.find(node => node.textContent.includes(title));
                range.selectNodeContents(text);
                const edges = Array.from(range.getClientRects(), rect => rect.right);
                return Math.max(...edges) - window.innerWidth;
            }""",
                title,
            )
        )
    assert all(amount <= 1 for amount in overflow.values()), "\n".join(
        f"{surface}: {amount:g}px beyond viewport or container"
        for surface, amount in overflow.items()
    )


def test_nonconformance_can_be_signed_on_the_full_page_without_javascript(
    browser, live_server, demo, ready_nc
):
    with browser.new_context(base_url=live_server.url, java_script_enabled=False) as context:
        page = context.new_page()
        sign_in(page, "demo_supervisor", demo.password)
        detail_url = f"/quality/nonconformances/{ready_nc.pk}/"
        page.goto(detail_url)
        page.get_by_role("link", name="Close nonconformance", exact=True).click()
        expect(page).to_have_url(live_server.url + detail_url + "close/")
        expect(page.get_by_role("dialog")).to_have_count(0)
        main = page.get_by_role("main")
        expect(main.get_by_role("group", name="What you sign")).to_contain_text(ready_nc.title)
        sign(main, FIRST_NOTE, demo.password)
        expect(page).to_have_url(live_server.url + detail_url)
        expect(page.get_by_text("Nonconformance closed and signed.", exact=True)).to_be_visible()
        disclosure = panel_disclosure(overview(page), 1)
        expect(disclosure).to_contain_text(FIRST_NOTE)
        closing = NonconformanceClosing.objects.get(nonconformance=ready_nc, number=1)
        signed = SignOff.objects.get(pk=closing.sign_off_id)
        assert signoffs.intact(signed)
        assert signoffs.signed(signed)["record"]["closing"] == {"number": 1, "note": FIRST_NOTE}
