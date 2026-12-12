"""Round 1. Plan forms, programme changes, history and report facts on synthetic records."""

import logging
from datetime import date, timedelta
from html import unescape

import pytest
from django.contrib.messages import get_messages
from django.utils.html import strip_tags

from core import signoffs
from core.models import AuditEvent
from internal_audits import services
from internal_audits.models import Audit
from internal_audits.tests.conftest import fresh, go, prepare_and_sign
from internal_audits.tests.test_pages import form_inputs, main, url
from internal_audits.tests.test_programme_services import add, approve, write
from internal_audits.tests.test_review_audits_round1_forms import browser, submit
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

pytestmark = pytest.mark.django_db
END = date(2028, 3, 31)


@pytest.fixture
def open_programme(modules_on, aud, monkeypatch):
    monkeypatch.setattr(services, "laboratory_today", lambda: END)
    return write(aud, period_from=END.replace(month=1, day=1), period_to=END)


@pytest.fixture
def first_item(open_programme, aud, sup):
    item = add(open_programme, aud, area="Synthetic receiving bay")
    approve(open_programme, sup)
    return fresh(item)


def drawn_plan(editor, route, audit, item, plan_args, sup):
    if route == "edit":
        page = editor.get(url("plan", audit.pk))
    else:
        page = editor.get(url("create"), {"item": item.pk})
    fields = PostedControls(page).values
    if route == "create":
        assert fields["items"] == str(item.pk)
        assert fields["areas"] == item.area
        fields.update(
            criteria=plan_args["criteria"],
            team=plan_args["team"].pk,
            manager=plan_args["manager"].pk,
            lead=sup.pk,
            planned_from=END,
            planned_to=END,
        )
    else:
        fields["reason"] = "Include the receiving bay."
        assert item.pk in page.context["form"].fields["items"].queryset.values_list("pk", flat=True)
    return {**fields, "title": "Synthetic March checks", "items": [item.pk]}


def change_availability(change, item, editor, monkeypatch):
    programme = item.programme
    if change == "removed":
        submit(
            editor,
            url("programme-item-remove", programme.pk, item.pk),
            reason="The section moved to a different site.",
        )
    elif change == "shorter-period":
        address = url("programme-edit", programme.pk)
        fields = PostedControls(editor.get(address)).values
        result = editor.post(
            address,
            {**fields, "period_to": END - timedelta(days=1), "reason": "Close a day earlier."},
        )
        assert result.status_code == 302
    else:
        assert change == "next-day"
        monkeypatch.setattr(services, "laboratory_today", lambda: END + timedelta(days=1))


@pytest.mark.parametrize("route", ["create", "edit"])
@pytest.mark.parametrize("change", ["removed", "shorter-period", "next-day"])
def test_newly_unavailable_item_refused_and_plan_can_be_retried(
    route, change, first_item, make_audit, aud, sup, plan_args, monkeypatch
):
    audit = make_audit() if route == "edit" else None
    address = url("plan", audit.pk) if audit else url("create")
    planner, keeper = browser(aud), browser(sup)
    fields = drawn_plan(planner, route, audit, first_item, plan_args, sup)
    change_availability(change, first_item, keeper, monkeypatch)

    count = AuditEvent.objects.filter(object_type="internal_audits.audit").count()
    refused = planner.post(address, fields)
    assert refused.status_code == 200
    assert refused.context["form"].errors.keys() == {"items"}
    retry = PostedControls(refused).values
    assert retry["title"] == fields["title"]
    assert "items" not in retry
    assert AuditEvent.objects.filter(object_type="internal_audits.audit").count() == count
    assert Audit.objects.count() == (1 if audit else 0)
    if audit:
        assert fresh(audit).revision == audit.revision

    assert planner.post(address, retry).status_code == 302
    saved = Audit.objects.get(title=fields["title"])
    assert not services.live_coverage(saved).exists()


@pytest.mark.parametrize("route", ["create", "edit"])
def test_programme_ending_overnight_leaves_a_visible_validation_message(
    route, first_item, make_audit, aud, sup, plan_args, monkeypatch
):
    audit = make_audit() if route == "edit" else None
    address = url("plan", audit.pk) if audit else url("create")
    planner = browser(aud)
    fields = drawn_plan(planner, route, audit, first_item, plan_args, sup)
    monkeypatch.setattr(services, "laboratory_today", lambda: END + timedelta(days=1))
    result = planner.post(address, fields)
    errors = list(result.context["form"].errors["items"])
    section = main(result).split('<legend class="h6">Audit programme</legend>')[1]
    shown = " ".join(unescape(strip_tags(section.split("</fieldset>")[0])).split())
    assert any(message in shown for message in errors), (errors, shown)


@pytest.mark.parametrize("change", ["removed", "shorter-period", "next-day"])
def test_existing_item_can_be_kept_and_explicitly_taken_off_after_change(
    change, first_item, make_audit, aud, sup, plan_args, monkeypatch
):
    audit = make_audit(items=[first_item])
    planner, keeper = browser(aud), browser(sup)
    fields = drawn_plan(planner, "edit", audit, first_item, plan_args, sup)
    change_availability(change, first_item, keeper, monkeypatch)
    address = url("plan", audit.pk)
    assert planner.post(address, fields).status_code == 302
    row = services.live_coverage(audit).get()
    assert row.item_id == first_item.pk and row.removed_at is None

    page = planner.get(address)
    fields = PostedControls(page).values
    fields["reason"] = "Remove the area from this audit."
    assert fields.pop("items") == str(first_item.pk)
    assert planner.post(address, fields).status_code == 302
    assert fresh(row).removed_by == aud and fresh(row).removed_at is not None

    page = planner.get(address)
    assert first_item.pk not in page.context["form"].fields["items"].queryset.values_list(
        "pk", flat=True
    )


def test_previous_release_title_edit_preserves_programme_items(first_item, make_audit, aud):
    """During rollout 11ae4cc can draw Edit plan for an audit created on the new release.

    Post the browser controls that version renders. Its template has no programme checkbox.
    """
    audit = make_audit(items=[first_item])
    address = url("plan", audit.pk)
    editor = browser(aud)
    controls = PostedControls(editor.get(address)).values
    previous_names = {
        "title",
        "areas",
        "processes",
        "requirements",
        "criteria",
        "planned_from",
        "planned_to",
        "team",
        "manager",
        "lead",
        "auditors",
        "reason",
        "expected_revision",
        "csrfmiddlewaretoken",
    }
    fields = {name: value for name, value in controls.items() if name in previous_names}
    result = editor.post(address, {**fields, "title": "Updated by the earlier form"})
    if result.status_code == 200:
        assert fresh(audit).title == audit.title
    else:
        assert result.status_code == 302
        assert fresh(audit).title == "Updated by the earlier form"
    kept = list(services.live_coverage(audit).values_list("item_id", flat=True))
    assert kept == [first_item.pk], "A title-only edit on the earlier form took the item off"


def test_another_planners_item_change_makes_the_drawn_plan_stale(first_item, make_audit, aud, sup):
    audit = make_audit()
    address = url("plan", audit.pk)
    planner, colleague = browser(aud), browser(sup)
    old = PostedControls(planner.get(address)).values
    another = PostedControls(colleague.get(address)).values
    assert (
        colleague.post(
            address, {**another, "items": [first_item.pk], "reason": "Add the receiving bay."}
        ).status_code
        == 302
    )
    declined = planner.post(
        address, {**old, "title": "Second planner's title", "reason": "Clarify the title."}
    )
    assert declined.status_code == 200
    assert services.STALE in declined.context["form"].non_field_errors()
    assert PostedControls(declined).values["title"] == "Second planner's title"
    assert fresh(audit).title == audit.title
    assert services.live_coverage(audit).get().item_id == first_item.pk


def test_plan_history_names_both_programmes_and_only_their_codes(
    first_item, aud, sup, make_audit, tech, agent, manager, admin, aud2, caplog
):
    second_programme = write(
        aud, title="Synthetic third party logistics", period_from=END, period_to=END
    )
    second_item = add(second_programme, aud, area="Synthetic dispatch station")
    approve(second_programme, sup)
    audit = make_audit(items=[first_item])
    plan = url("plan", audit.pk)
    editor = browser(aud)
    fields = PostedControls(editor.get(plan)).values
    reason = "Select dispatch for this review."
    caplog.set_level(logging.INFO)
    done = editor.post(plan, {**fields, "items": [second_item.pk], "reason": reason})
    assert done.status_code == 302
    event = AuditEvent.objects.get(action="internal_audit.plan_updated", object_id=str(audit.pk))
    assert event.before["programme_item_ids"] == [first_item.pk]
    assert event.after["programme_item_ids"] == [second_item.pk]
    assert second_item.area not in str(event.after)
    for record in caplog.records:
        assert (
            first_item.area not in record.getMessage()
            and second_item.area not in record.getMessage()
        )
    surfaces = (done.url, *(str(message) for message in get_messages(done.wsgi_request)))
    assert all(
        item.area not in surface for item in (first_item, second_item) for surface in surfaces
    )

    before = f"{first_item.programme.number} item 1"
    after = f"{second_programme.number} item 1"
    for account in (sup, aud, aud2, tech, agent, manager, admin):
        page = browser(account).get(done.url)
        assert page.status_code == 200
        entry = next(row for row in page.context["history"] if row["title"] == "Plan changed")
        assert entry["changes"] == [("Programme items", before, after)]
        assert entry["actor"] == aud and entry["reason"] == reason
        panel = main(page).split('id="history-heading"')[1]
        assert before in panel and after in panel and reason in panel
        assert first_item.area not in panel and second_item.area not in panel


def test_report_and_acknowledgement_preserve_plan_item_identity_without_signing_it(
    first_item, make_audit, sup, aud, manager
):
    audit = make_audit(items=[first_item])
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    running = go(services.start, sup, audit, reason="The audit team is ready to begin.")
    report = prepare_and_sign(sup, running, summary="Synthetic checks complete.")
    signature = services.report_sign_off(report)
    assert signoffs.intact(signature)
    facts = signoffs.signed(signature)["record"]
    assert first_item.area not in str(facts)
    assert first_item.programme.number not in str(facts)
    assert "programme_item_ids" not in facts and "programme_item_ids" not in facts["audit"]

    keeper = browser(aud)
    submit(
        keeper,
        url("programme-item-remove", first_item.programme_id, first_item.pk),
        reason="The work moved after the report.",
    )
    closed = go(
        services.acknowledge, manager, report, reason="I have reviewed the approved report."
    )
    assert closed.status == "closed" and signoffs.intact(fresh(signature))
    assert signoffs.signed(fresh(signature))["record"] == facts
    assert services.live_coverage(closed).get().item_id == first_item.pk
    page = keeper.get(url("detail", closed.pk))
    assert first_item.area in main(page) and "(removed from the programme)" in main(page)


def test_resumed_plan_keeps_only_item_choices_still_offered(
    first_item, make_audit, aud, sup, open_programme
):
    waiting = add(open_programme, sup, area="Synthetic packaging station")
    approve(open_programme, sup)
    audit = make_audit()
    editor, keeper = browser(aud), browser(sup)
    address = url("plan", audit.pk)
    page = editor.get(address)
    keep_page(
        editor,
        aud,
        page,
        {
            "title": "Typed before sign-out",
            "auditors": [],
            "items": [str(first_item.pk), str(waiting.pk)],
        },
    )
    submit(
        keeper,
        url("programme-item-remove", open_programme.pk, waiting.pk),
        reason="Remove the packaging station.",
    )
    resumed = editor.get(address)
    assert resumed.context["kept"]["restored"] and resumed.context["kept"]["missed"]
    restored = PostedControls(resumed).values
    assert restored["items"] == str(first_item.pk) and restored["title"] == "Typed before sign-out"
    assert restored["expected_revision"] == str(form_inputs(page)["expected_revision"])
    restored["reason"] = "Clarify audit coverage."
    assert editor.post(address, restored).status_code == 302
    assert services.live_coverage(audit).get().item_id == first_item.pk
