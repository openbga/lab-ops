"""Round 3 checks of the revised CAPA migration, forms, closing reader and operator help."""

import json
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import urlencode

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from nonconformance import capa_selectors, capa_services, services
from nonconformance.models import CapaStatus, Status
from nonconformance.tests import test_capa_pages as pages
from nonconformance.tests import test_capa_planned_check as planned
from nonconformance.tests import test_capa_services as flow
from nonconformance.tests.test_kept_typing import drawn_revision, kept_then_signed_in
from tests import test_review_capa_planned_check as prior
from tests import test_review_capa_planned_check_verify as adopted

pytestmark = pytest.mark.django_db

admin = prior.admin
agent = prior.agent
clinic = prior.clinic
ctx = prior.ctx
helper = prior.helper
lead = prior.lead
lead2 = prior.lead2
make_user = prior.make_user
module_on = prior.module_on
no_role = prior.no_role
plain_static_storage = prior.plain_static_storage
portal = prior.portal
previous_release = adopted.previous_release
quick_password_hasher = prior.quick_password_hasher
tech = prior.tech


def observations(ctx):
    return list(ctx.capa.checks.values_list("number", "plan_revision", "note"))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("first", "second", "different_time"),
    [
        # Documented limit (docs/architecture.md, migration 0008): two checks of one revision with
        # the same result, note, person and time to the microsecond, the second written by the
        # release before, read as one. Adopted after round 3.
        pytest.param("previous", "previous", False, marks=pytest.mark.xfail(strict=True)),
        pytest.param("current", "previous", False, marks=pytest.mark.xfail(strict=True)),
        ("current", "current", False),
        ("previous", "current", False),
        ("previous", "previous", True),
    ],
    ids=["old_old", "current_old", "current_current", "old_current", "old_old_later_clock"],
)
def test_two_committed_observations_have_two_numbers(
    ctx, previous_release, monkeypatch, first, second, different_time
):
    flow.to_effectiveness(ctx)
    revision = flow.rev(ctx)
    start = timezone.now()
    note = "Both handover sheets agree."
    for index, release in enumerate((first, second)):
        instant = start + timedelta(microseconds=index if different_time else 0)
        if release == "previous":
            adopted.old_call(
                previous_release,
                ctx,
                "record_effectiveness",
                ctx.agent,
                result="effective",
                note=note,
                instant=instant,
            )
        else:
            with monkeypatch.context() as fixed:
                fixed.setattr(timezone, "now", lambda instant=instant: instant)
                flow.check(ctx, note=note)
    assert flow.rev(ctx) == revision + 2
    assert (
        AuditEvent.objects.filter(
            action="capa.effectiveness_recorded", object_id=str(ctx.capa.pk)
        ).count()
        == 2
    )
    flow.close(ctx)
    [closing] = capa_selectors.closings(ctx.capa)
    assert closing.intact
    assert (observations(ctx), [c["number"] for c in closing.signed["earlier_checks"]]) == (
        [(1, 1, note), (2, 1, note)],
        [1],
    )


@pytest.mark.django_db(transaction=True)
def test_identical_observation_after_reopening_belongs_to_the_new_approved_plan(
    ctx, previous_release
):
    flow.to_effectiveness(ctx)
    instant = timezone.now()
    note = "Receiving totals agree."

    def record():
        adopted.old_call(
            previous_release,
            ctx,
            "record_effectiveness",
            ctx.agent,
            result="effective",
            note=note,
            instant=instant,
        )

    record()
    flow.close(ctx)
    original = ctx.capa.checks.get().planned
    flow.reopen(ctx)
    revised = "Include the receiving and dispatch sheets."
    prior._review_plan(ctx, flow.cur(ctx).check_from, revised, "Include dispatch.")
    flow.submit(ctx)
    flow.approve(ctx)
    flow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    assert flow.cur(ctx).effectiveness == ""
    record()
    assert flow.cur(ctx).approved_revision == 2
    flow.close(ctx)
    second, first = capa_selectors.closings(ctx.capa)
    assert (second.number, first.number) == (2, 1) and first.intact and second.intact
    assert (first.signed["planned_check"]["what"], second.signed["planned_check"]["what"]) == (
        original,
        revised,
    )
    assert (
        list(ctx.capa.checks.values_list("number", "plan_revision", "planned")),
        [item["number"] for item in second.signed["earlier_checks"]],
    ) == ([(1, 1, original), (2, 2, revised)], [1])


def test_reader_accepts_consecutive_earlier_checks_across_reopenings(ctx):
    flow.to_checked(ctx)
    flow.close(ctx)
    for round_number in (2, 3):
        flow.reopen(ctx)
        flow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
        flow.check(ctx, note=f"Receiving review {round_number}.")
        flow.close(ctx)
    readings = capa_selectors.closings(ctx.capa)
    assert all(row.intact for row in readings)
    assert [
        (row.number, [c["number"] for c in row.signed["earlier_checks"]]) for row in readings
    ] == [(3, [1, 2]), (2, [1]), (1, [])]


def send_form(client, url, surface, values, *, drawn=None):
    """Use the browser's representation of textarea line breaks for each form surface."""
    headers = {"X-VR-Form": "1", "HX-Request": "true"} if surface == "dialog" else {}
    drawn = drawn if drawn is not None else client.get(url, headers=headers)
    assert drawn.status_code == 200
    data = {**pages.hidden_fields(drawn), **values}
    for name, value in data.items():
        if isinstance(value, str):
            visible = value.replace("\r\n", "\n").replace("\r", "\n")
            data[name] = visible if surface == "dialog" else visible.replace("\n", "\r\n")
    return client.post(
        url, urlencode(data), content_type="application/x-www-form-urlencoded", headers=headers
    )


def assert_saved(response, surface):
    if surface == "dialog":
        assert response.status_code == 204 and response.has_header("HX-Redirect")
    else:
        assert response.status_code == 302


@pytest.mark.parametrize(("create_on", "edit_on"), [("page", "dialog"), ("dialog", "page")])
@pytest.mark.parametrize("kind", ["capa", "nonconformance"])
def test_saving_an_unchanged_action_across_surfaces_preserves_its_work(
    client, ctx, kind, create_on, edit_on
):
    client.force_login(ctx.agent)
    due = timezone.localdate() + timedelta(days=3)
    data = {
        "reason": "Verify both trays.",
        "description": "Read the first tray.\nRead the second tray.",
        "due_on": due.isoformat(),
    }
    if kind == "capa":
        flow.investigate(ctx)
        record = ctx.capa
        name = "capa-action"
        data.update(kind="corrective", owner=ctx.tech.pk, done_when="Both trays reconciled.")
    else:
        record = flow.make_nc(ctx)
        name = "action"
        data["assignee"] = ctx.tech.pk
    create_url = reverse(f"nonconformance:{name}-add", args=[record.pk])
    assert_saved(send_form(client, create_url, create_on, data), create_on)
    action = record.actions.get()
    expected_text = data["description"]
    if create_on == "page":
        expected_text = expected_text.replace("\n", "\r\n")
    assert action.description == expected_text
    if kind == "capa":
        flow.submit(ctx)
        flow.approve(ctx)
        extension = capa_services.ask_extension(
            actor=ctx.tech,
            capa=record,
            expected_revision=flow.rev(ctx),
            action=action,
            new_due_on=due + timedelta(days=1),
            reason="Include the late shift.",
        )
    else:
        record.refresh_from_db()
        record = services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=ctx.agent,
            nc=record,
            expected_revision=record.revision,
            status=Status.VERIFICATION,
        )
        services.record_effectiveness(
            actor=ctx.agent,
            nc=record,
            expected_revision=record.revision,
            result="not_effective",
            note="Review incomplete.",
        )
    record.refresh_from_db()
    before = record.revision
    edit_url = reverse(f"nonconformance:{name}-edit", args=[record.pk, action.pk])
    response = send_form(client, edit_url, edit_on, {**data, "reason": "Reviewed at handover."})
    record.refresh_from_db()
    action.refresh_from_db()
    if kind == "capa":
        extension.refresh_from_db()
        assert (
            record.revision,
            action.state,
            action.approved_in,
            record.plan_changed,
            extension.state,
        ) == (before, "open", 1, False, "asked")
    else:
        assert (record.revision, record.effectiveness, record.effectiveness_note) == (
            before,
            "not_effective",
            "Review incomplete.",
        )
    assert response.status_code == 200
    assert "Change at least one detail" in str(response.context["form"].non_field_errors())


@pytest.mark.parametrize("author", ["page", "dialog", "service"])
def test_unchanged_multiline_check_keeps_its_approved_revision(client, ctx, author):
    client.force_login(ctx.agent)
    today = timezone.localdate()
    visible = "Review receipts.\nCompare dispatches."
    url = prior.form_address(ctx, "check-plan")
    values = {
        "check_from": today.isoformat(),
        "check_plan": visible,
        "reason": "Confirm dispatches agree.",
    }
    if author == "service":
        prior._review_plan(ctx, today, visible.replace("\n", "\r\n"))
    else:
        assert_saved(send_form(client, url, author, values), author)
    flow.to_implementing(ctx)
    current = flow.cur(ctx)
    [approval] = capa_selectors.approvals(current)
    assert (
        approval.intact
        and approval.signed["record"]["effectiveness_check"]["what"] == current.check_plan
    )
    assert not current.plan_changed
    edit_on = "page" if author == "dialog" else "dialog"
    response = send_form(client, url, edit_on, {**values, "reason": "Reviewed at handover."})
    after = flow.cur(ctx)
    assert (after.plan_changed, after.revision, after.check_plan) == (
        False,
        current.revision,
        current.check_plan,
    )
    assert response.status_code == 200
    assert "Change at least one detail" in str(response.context["form"].non_field_errors())


def test_kept_plan_at_limit_and_reason_can_be_saved_in_dialog(ctx):
    flow.to_implementing(ctx)
    url = prior.form_address(ctx, "check-plan")
    visible = "x" * 1997 + "\nyz"
    values = {
        "check_plan": visible,
        "check_from": flow.cur(ctx).check_from.isoformat(),
        "reason": "Sample both shifts.\nAllow for handover.",
    }
    resumed, draft = kept_then_signed_in(ctx.agent, url, values)
    restored = resumed.get(url)
    assert drawn_revision(restored) == draft["v"]
    typed = {name: restored.context["form"][name].value() for name in values}
    assert typed == values
    result = send_form(resumed, url, "dialog", typed, drawn=restored)
    assert_saved(result, "dialog")
    assert flow.cur(ctx).check_plan == visible
    event = AuditEvent.objects.filter(
        action="capa.check_planned", object_id=str(ctx.capa.pk)
    ).latest("occurred_at")  # adopted: audit events have UUID keys
    assert event.reason == typed["reason"]


@pytest.mark.parametrize("result", ["effective", "not_effective"])
def test_legacy_note_only_describes_the_missing_date(client, ctx, result):
    prior._review_migrated_result(ctx, result)
    client.force_login(ctx.agent)
    note = "so no day is set for its check"
    before = prior.form_read(client, ctx, "detail")
    assert not before.context["can_check"]
    assert (note in pages.main(before)) == (result == "effective")
    flow.verify(ctx)
    after = prior.form_read(client, ctx, "detail")
    assert bool(after.context["can_check"]) == (result == "effective")
    assert (note in pages.main(after)) == (result == "effective")


def test_legacy_planning_help_accounts_for_an_existing_failed_check(ctx, settings):
    prior._review_migrated_result(ctx, "not_effective")
    flow.verify(ctx)
    record = flow.cur(ctx)
    assert not record.check_plan and record.check_from is None
    assert record.status == CapaStatus.EFFECTIVENESS_CHECK
    assert record.actions.get().state == "verified"
    with pytest.raises(ValidationError, match="move it back to Implementing and change the plan"):
        flow.check(ctx)
    path = settings.BASE_DIR / "docs/pages/nonconformance/capa-check-plan.json"
    guide = json.loads(path.read_text())
    rule = next(
        item["description"]
        for section in guide["sections"]
        for item in section.get("items", [])
        if item["label"] == "Plans approved before checks were planned"
    )
    if "waits only" in rule:
        assert "failed" in rule.lower() or "not effective" in rule.lower(), rule


@pytest.mark.parametrize(
    ("zone", "day"),
    [
        ("Australia/Lord_Howe", date(2027, 10, 3)),
        ("Pacific/Kiritimati", date(2027, 1, 1)),
        ("America/St_Johns", date(2027, 11, 7)),
    ],
)
def test_day_fixture_starts_at_local_noon_and_advances_elapsed_time(monkeypatch, zone, day):
    clock = [datetime(2027, 9, 3, 1, tzinfo=UTC)]
    with timezone.override(zone):
        monkeypatch.setattr(timezone, "now", lambda: clock[0])
        planned.on_day(monkeypatch, day)
        initial = timezone.now().astimezone(UTC)
        assert timezone.localtime(initial).date() == day
        assert timezone.localtime(initial).time() == time(12)
        clock[0] += timedelta(seconds=9)
        assert timezone.now().astimezone(UTC) == initial + timedelta(seconds=9)
        assert timezone.localdate(initial) == day


@pytest.mark.django_db(transaction=True)
def test_older_closing_and_new_closing_after_reopen_keep_their_own_signed_fields(
    ctx, previous_release
):
    flow.to_checked(ctx)
    flow.check(ctx, note="Review at handover.")
    expected = capa_services.closing_facts(flow.cur(ctx))["effectiveness"]
    adopted.old_call(previous_release, ctx, "close", ctx.lead2, note="Both benches agree.")
    [old] = capa_selectors.closings(ctx.capa)
    assert old.intact and old.signed["effectiveness"] == expected
    assert "earlier_checks" not in old.signed and "planned_check" not in old.signed
    flow.reopen(ctx)
    flow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    flow.check(ctx, note="Review after reopening.")
    flow.close(ctx)
    current, previous = capa_selectors.closings(ctx.capa)
    assert (current.number, previous.number) == (2, 1) and current.intact and previous.intact
    assert previous.signed == old.signed
    assert [item["number"] for item in current.signed["earlier_checks"]] == [1, 2]
    assert current.signed["effectiveness"]["note"] == "Review after reopening."


@pytest.mark.parametrize("surface", ["page", "dialog"])
def test_approved_plan_accepts_a_kept_multiline_reason_at_its_displayed_limit(ctx, surface):
    flow.to_implementing(ctx)
    url = prior.form_address(ctx, "check-plan")
    reason = "r" * 3998 + "\nx"
    data = {
        "check_plan": "Include the morning and evening sheets.",
        "check_from": flow.cur(ctx).check_from.isoformat(),
        "reason": reason,
    }
    resumed, _ = kept_then_signed_in(ctx.agent, url, data)
    drawn = resumed.get(url)
    field = drawn.context["form"]["reason"]
    assert field.value() == reason
    assert len(reason) == int(field.field.widget.attrs["maxlength"])
    submitted = send_form(resumed, url, surface, data, drawn=drawn)
    assert submitted.status_code == (302 if surface == "page" else 204), (
        submitted.context["form"].errors.as_data() if submitted.context else submitted.status_code
    )
    event = AuditEvent.objects.filter(
        action="capa.check_planned", object_id=str(ctx.capa.pk)
    ).latest("occurred_at")  # adopted: audit events have UUID keys
    # Adopted after round 3: the reason's line breaks are written one way from either surface.
    assert event.reason == reason
