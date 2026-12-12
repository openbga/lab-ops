"""Independent round 4 checks of CAPA plan and action text, audit history and check retention."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from nonconformance import capa_selectors, capa_services, services
from nonconformance.models import CapaStatus, Status
from nonconformance.tests import test_capa_services as flow
from nonconformance.tests.test_kept_typing import drawn_revision, kept_then_signed_in
from tests import test_review_capa_planned_check as prior
from tests import test_review_capa_planned_check_confirm as surfaces
from tests import test_review_capa_planned_check_verify as workers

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
previous_release = workers.previous_release
quick_password_hasher = prior.quick_password_hasher
tech = prior.tech


def events(record, action):
    return AuditEvent.objects.filter(
        object_type=record._meta.label_lower, object_id=str(record.pk), action=action
    )


DESCRIPTION = "Review both benches.  \rNorth bench.\r\nSouth bench."
DONE_WHEN = "First reading.\r\n\rSecond reading."
REASON = "Include the evening shift."


@pytest.mark.parametrize(
    ("stored", "new", "equivalent"),
    [
        ("A\r\nB\rC\nD", "A\nB\r\nC\rD", True),
        ("A  \rB  ", "A  \nB  ", True),
        ("A\r\r\nB", "A\n\nB", True),
        ("A  \r\nB", "A\nB", False),
        ("A \rB", "A \nB ", False),
        ("A\r\r\nB", "A\nB", False),
        ("A\rB", "A\nC", False),
    ],
)
def test_kept_text_changes_only_the_representation_of_line_breaks(stored, new, equivalent):
    assert services.kept_text(new, stored) == (stored if equivalent else new)


@pytest.mark.parametrize("edit", ["unchanged", "due_on", "description", "done_when"])
def test_capa_action_edit_keeps_each_untouched_field_and_audits_the_actual_change(ctx, edit):
    flow.investigate(ctx)
    action = flow.add(ctx, description=DESCRIPTION, done_when=DONE_WHEN)
    flow.submit(ctx)
    flow.approve(ctx)
    extension = capa_services.ask_extension(
        actor=ctx.tech,
        capa=ctx.capa,
        expected_revision=flow.rev(ctx),
        action=action,
        new_due_on=action.due_on + timedelta(days=4),
        reason="Finish the late shift.",
    )
    revision = flow.rev(ctx)
    [first] = capa_selectors.approvals(ctx.capa)
    values = dict(
        kind=action.kind,
        owner=ctx.tech,
        due_on=action.due_on,
        description="Review both benches.  \nNorth bench.\nSouth bench.  ",
        done_when="First reading.\n\nSecond reading.",
    )
    expected_description, expected_done = DESCRIPTION, DONE_WHEN
    if edit == "description":
        # A space at the end of an internal line is a real difference.
        expected_description = values["description"] = (
            "Review both benches. \nNorth bench.\nSouth bench."
        )
    elif edit == "done_when":
        expected_done = values["done_when"] = "First reading.\rThird reading."
    elif edit == "due_on":
        values["due_on"] += timedelta(days=1)
    kwargs = dict(
        actor=ctx.agent,
        capa=ctx.capa,
        action=action,
        expected_revision=revision,
        reason=REASON,
        **values,
    )
    if edit == "unchanged":
        with pytest.raises(ValidationError, match="Change at least one detail"):
            capa_services.update_action(**kwargs)
    else:
        capa_services.update_action(**kwargs)
    action.refresh_from_db()
    extension.refresh_from_db()
    current = flow.cur(ctx)
    assert (action.description, action.done_when) == (expected_description, expected_done)
    updates = events(action, "capa_action.updated")
    lapses = events(action, "capa_action.extension_lapsed")
    if edit == "unchanged":
        assert (
            current.revision,
            current.plan_changed,
            action.state,
            action.approved_in,
            extension.state,
        ) == (revision, False, "open", 1, "asked")
        assert not updates.exists() and not lapses.exists()
        return
    assert (
        current.revision,
        current.plan_changed,
        action.state,
        action.approved_in,
        extension.state,
    ) == (revision + 1, True, "planned", None, "lapsed")
    assert lapses.count() == 1
    event = updates.get()
    assert (event.actor_id, event.reason) == (ctx.agent.pk, REASON)
    assert (event.before["description"], event.before["done_when"]) == (DESCRIPTION, DONE_WHEN)
    assert (event.after["description"], event.after["done_when"]) == (
        expected_description,
        expected_done,
    )
    flow.submit(ctx)
    flow.approve(ctx)
    latest, original = capa_selectors.approvals(ctx.capa)
    assert original.intact and latest.intact and original.signed == first.signed
    [signed] = latest.signed["record"]["actions"]
    assert (signed["description"], signed["done_when"]) == (expected_description, expected_done)


@pytest.mark.parametrize("edit", ["unchanged", "due_on", "description"])
def test_nc_action_history_and_effectiveness_follow_only_a_real_change(ctx, edit):
    nc = flow.make_nc(ctx)
    due = timezone.localdate() + timedelta(days=2)
    action = services.add_action(
        reason="Address the cause found in the review.",
        actor=ctx.agent,
        nc=nc,
        expected_revision=nc.revision,
        description=DESCRIPTION,
        assignee=ctx.tech,
        due_on=due,
    )
    nc.refresh_from_db()
    nc = services.change_status(
        reason="Move to the next stage of the investigation.",
        actor=ctx.agent,
        nc=nc,
        expected_revision=nc.revision,
        status=Status.VERIFICATION,
    )
    nc = services.record_effectiveness(
        actor=ctx.agent,
        nc=nc,
        expected_revision=nc.revision,
        result="not_effective",
        note="Late shift outstanding.",
    )
    revision = nc.revision
    submitted = DESCRIPTION.replace("\r\n", "\n").replace("\r", "\n")
    if edit == "description":
        submitted = submitted.replace("South", "West") + "\rLate shift."
    if edit == "due_on":
        due += timedelta(days=1)
    kwargs = dict(
        actor=ctx.agent,
        nc=nc,
        expected_revision=revision,
        action=action,
        assignee=ctx.tech,
        due_on=due,
        description=submitted,
        reason=REASON,
    )
    if edit == "unchanged":
        with pytest.raises(ValidationError, match="Change at least one detail"):
            services.update_action(**kwargs)
    else:
        services.update_action(**kwargs)
    nc.refresh_from_db()
    action.refresh_from_db()
    updates = events(action, "corrective_action.updated")
    cleared = events(nc, "nonconformance.effectiveness_cleared")
    expected = submitted if edit == "description" else DESCRIPTION
    assert action.description == expected
    if edit == "unchanged":
        assert (nc.revision, nc.effectiveness, nc.effectiveness_note) == (
            revision,
            "not_effective",
            "Late shift outstanding.",
        )
        assert not updates.exists() and not cleared.exists()
    else:
        assert (nc.revision, nc.effectiveness, nc.effectiveness_note) == (revision + 1, "", "")
        event = updates.get()
        assert (event.before["description"], event.after["description"], event.reason) == (
            DESCRIPTION,
            expected,
            REASON,
        )
        clear = cleared.get()
        assert (clear.before["effectiveness_note"], clear.after["effectiveness_note"]) == (
            "Late shift outstanding.",
            "",
        )


@pytest.mark.parametrize("edit", ["unchanged", "day", "text"])
def test_check_plan_edits_preserve_the_signed_text_and_audit_both_values(ctx, client, edit):
    original_day = timezone.localdate()
    prior._review_plan(ctx, original_day, DESCRIPTION)
    # Adopted after round 4: the planning service writes the text's line breaks one way, as its
    # form does, so what it stored is DESCRIPTION written so.
    stored = flow.cur(ctx).check_plan
    assert stored == services.one_way(DESCRIPTION)
    flow.to_implementing(ctx)
    revision = flow.rev(ctx)
    [initial] = capa_selectors.approvals(ctx.capa)
    assert initial.signed["record"]["effectiveness_check"]["what"] == stored
    client.force_login(ctx.agent)
    changes = events(ctx.capa, "capa.check_planned")
    before_ids = set(changes.values_list("pk", flat=True))
    submitted = stored.replace("\r\n", "\n").replace("\r", "\n")
    if edit == "text":
        submitted = submitted.replace("  \n", " \n")
    day = original_day + timedelta(days=1 if edit == "day" else 0)
    result = surfaces.send_form(
        client,
        prior.form_address(ctx, "check-plan"),
        "page",
        {
            "check_plan": submitted + "  ",
            "check_from": day.isoformat(),
            "reason": "Include dispatch.\nCompare both shifts.",
        },
    )
    current = flow.cur(ctx)
    if edit == "unchanged":
        assert result.status_code == 200
        assert "Change at least one detail" in str(result.context["form"].non_field_errors())
        assert (current.revision, current.plan_changed, current.check_plan) == (
            revision,
            False,
            stored,
        )
        assert not changes.exclude(pk__in=before_ids).exists()
        return
    expected = submitted if edit == "text" else stored
    surfaces.assert_saved(result, "page")
    assert (current.revision, current.plan_changed, current.check_plan) == (
        revision + 1,
        True,
        expected,
    )
    event = changes.exclude(pk__in=before_ids).get()
    assert (event.before["check_plan"], event.after["check_plan"]) == (stored, expected)
    assert (event.before["check_from"], event.after["check_from"]) == (
        original_day.isoformat(),
        day.isoformat(),
    )
    assert event.reason == "Include dispatch.\nCompare both shifts."
    flow.submit(ctx)
    flow.approve(ctx)
    latest, first = capa_selectors.approvals(ctx.capa)
    assert first.intact and latest.intact and first.signed == initial.signed
    assert latest.signed["record"]["effectiveness_check"] == {
        "what": expected,
        "from": day.isoformat(),
    }


# Adopted after round 4: the page and service cases fail on main as well (a text area's limit
# counts a line break the page sends as CR LF twice, in every text area of the application). Only
# the planned check's form and service count it once in this change; the rest is a follow-up for
# every text area. The refusal stores nothing: an unchanged text never changes the action.
PRE_EXISTING = pytest.mark.xfail(
    strict=True,
    reason="Predates this change: a text area's length counts a CR LF line break twice; a "
    "follow-up for every text area of the application.",
)


@pytest.mark.parametrize(
    ("kind", "field", "limit"),
    [
        ("capa", "description", 2000),
        ("capa", "done_when", 1000),
        ("nonconformance", "description", 2000),
    ],
)
@pytest.mark.parametrize(
    "surface",
    [
        pytest.param("page", marks=PRE_EXISTING),
        "dialog",
        pytest.param("service", marks=PRE_EXISTING),
    ],
)
def test_due_date_can_change_with_an_unchanged_multiline_action_at_its_limit(
    client, ctx, kind, field, limit, surface
):
    client.force_login(ctx.agent)
    due = timezone.localdate() + timedelta(days=4)
    visible = "x" * (limit - 2) + "\ny"
    values = {
        "description": "Compare receipts.",
        "due_on": due.isoformat(),
        "reason": "Include both shifts.",
    }
    if kind == "capa":
        flow.investigate(ctx)
        record = ctx.capa
        route = "capa-action"
        values.update(owner=ctx.tech.pk, kind="corrective", done_when="Both shifts reviewed.")
    else:
        record = flow.make_nc(ctx)
        route = "action"
        values["assignee"] = ctx.tech.pk
    values[field] = visible
    create = reverse(f"nonconformance:{route}-add", args=[record.pk])
    surfaces.assert_saved(surfaces.send_form(client, create, "dialog", values), "dialog")
    action = record.actions.get()
    assert getattr(action, field) == visible
    if kind == "capa":
        flow.submit(ctx)
        flow.approve(ctx)
    url = reverse(f"nonconformance:{route}-edit", args=[record.pk, action.pk])
    drawn = client.get(url)
    assert int(drawn.context["form"][field].field.widget.attrs["maxlength"]) == len(visible)
    new_due = due + timedelta(days=1)
    if surface == "service":
        record.refresh_from_db()
        values.update(
            due_on=new_due,
            reason=REASON,
            actor=ctx.agent,
            action=action,
            expected_revision=record.revision,
        )
        values[field] = visible.replace("\n", "\r\n")
        if kind == "capa":
            values["owner"] = ctx.tech
            capa_services.update_action(capa=record, **values)
        else:
            values["assignee"] = ctx.tech
            services.update_action(nc=record, **values)
    else:
        values.update(due_on=new_due.isoformat(), reason=REASON)
        result = surfaces.send_form(client, url, surface, values, drawn=drawn)
        assert result.status_code == (302 if surface == "page" else 204), (
            result.context["form"].errors.as_data() if result.context else result.status_code
        )
    action.refresh_from_db()
    assert (getattr(action, field), action.due_on) == (visible, new_due)


@pytest.mark.parametrize("surface", ["service", "page", "dialog"])
def test_date_only_change_keeps_a_limit_length_plan_across_line_endings(ctx, client, surface):
    visible = "x" * 1998 + "\ny"
    today = timezone.localdate()
    prior._review_plan(ctx, today, visible)
    flow.to_implementing(ctx)
    new_day = today + timedelta(days=1)
    if surface == "service":
        prior._review_plan(ctx, new_day, visible.replace("\n", "\r\n"), REASON)
    else:
        client.force_login(ctx.agent)
        result = surfaces.send_form(
            client,
            prior.form_address(ctx, "check-plan"),
            surface,
            {"check_plan": visible, "check_from": new_day.isoformat(), "reason": REASON},
        )
        surfaces.assert_saved(result, surface)
    current = flow.cur(ctx)
    assert (current.check_plan, current.check_from, current.plan_changed) == (
        visible,
        new_day,
        True,
    )


@pytest.mark.parametrize("surface", ["page", "dialog"])
def test_kept_reason_survives_a_refused_edit_and_is_normalized_on_the_successful_save(ctx, surface):
    flow.to_implementing(ctx)
    url = prior.form_address(ctx, "check-plan")
    record = flow.cur(ctx)
    reason = "First shift.  \n\nSecond shift."
    values = {
        "check_plan": "Compare both shifts.",
        "check_from": record.check_from.isoformat(),
        "reason": reason,
    }
    resumed, draft = kept_then_signed_in(ctx.agent, url, values)
    drawn = resumed.get(url)
    assert drawn_revision(drawn) == draft["v"] == record.revision
    assert drawn.context["form"]["reason"].value() == reason
    changes = events(record, "capa.check_planned")
    before = set(changes.values_list("pk", flat=True))
    refused = surfaces.send_form(resumed, url, surface, {**values, "check_from": ""}, drawn=drawn)
    assert refused.status_code == 200 and "check_from" in refused.context["form"].errors
    assert refused.context["form"].cleaned_data["reason"] == reason
    assert set(changes.values_list("pk", flat=True)) == before
    accepted = surfaces.send_form(resumed, url, surface, values, drawn=refused)
    surfaces.assert_saved(accepted, surface)
    event = changes.exclude(pk__in=before).get()
    assert event == changes.latest("occurred_at")
    assert (event.reason, event.actor_id, event.after["check_plan"]) == (
        reason,
        ctx.agent.pk,
        values["check_plan"],
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("second_writer", ["previous", "current"])
def test_identical_plan_and_observation_survive_an_action_only_reapproval(
    ctx, previous_release, monkeypatch, second_writer
):
    flow.to_effectiveness(ctx)
    instant = timezone.now()
    note = "Both shifts agree."
    original = flow.cur(ctx)

    def record_previous():
        workers.old_call(
            previous_release,
            ctx,
            "record_effectiveness",
            ctx.agent,
            result="effective",
            note=note,
            instant=instant,
        )

    record_previous()
    flow.close(ctx)
    flow.reopen(ctx)
    added = flow.add(ctx, description="Include the dispatch bench.")
    flow.submit(ctx)
    flow.approve(ctx)
    flow.finish(ctx, action=added)
    flow.verify(ctx, action=added)
    flow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    assert list(ctx.capa.checks.values_list("number", flat=True)) == [1]
    if second_writer == "previous":
        record_previous()
    else:
        with monkeypatch.context() as fixed:
            fixed.setattr(timezone, "now", lambda: instant)
            flow.check(ctx, note=note)
    rows = list(ctx.capa.checks.order_by("number"))
    assert [(r.number, r.plan_revision) for r in rows] == [(1, 1), (2, 2)]
    for row in rows:
        assert (
            row.result,
            row.note,
            row.checked_at,
            row.checked_by_id,
            row.planned,
            row.planned_from,
        ) == ("effective", note, instant, ctx.agent.pk, original.check_plan, original.check_from)
    assert events(ctx.capa, "capa.effectiveness_recorded").count() == 2
    flow.close(ctx)
    latest, earlier = capa_selectors.closings(ctx.capa)
    assert earlier.intact and latest.intact
    assert earlier.signed["earlier_checks"] == []
    assert [(c["number"], c["plan_revision"]) for c in latest.signed["earlier_checks"]] == [(1, 1)]


@pytest.mark.django_db(transaction=True)
def test_an_identical_old_worker_failure_is_kept_and_applies_to_each_approved_revision(
    ctx, previous_release
):
    flow.to_effectiveness(ctx)
    instant = timezone.now()
    note = "The second shift still has a discrepancy."

    def record_failure():
        workers.old_call(
            previous_release,
            ctx,
            "record_effectiveness",
            ctx.agent,
            result="not_effective",
            note=note,
            instant=instant,
        )

    record_failure()
    flow.status(ctx, CapaStatus.IMPLEMENTING)
    tomorrow = timezone.localdate() + timedelta(days=1)
    prior._review_plan(ctx, tomorrow, "Repeat the two-shift review.", REASON)
    flow.submit(ctx)
    flow.approve(ctx)
    flow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    record_failure()
    current = flow.cur(ctx)
    latest = capa_services.failed_check(current)
    assert (latest.number, latest.plan_revision, latest.planned_from) == (2, 2, tomorrow)
    assert list(current.checks.values_list("number", "plan_revision", "result")) == [
        (1, 1, "not_effective"),
        (2, 2, "not_effective"),
    ]
    assert latest.checked_at == instant and latest.note == note
    flow.status(ctx, CapaStatus.IMPLEMENTING)
    with pytest.raises(ValidationError, match="Check 2 found revision 2"):
        flow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)


@pytest.mark.parametrize("result", ["effective", "not_effective"])
def test_unscheduled_legacy_recording_depends_on_the_result_and_actions_on_any_day(ctx, result):
    prior._review_migrated_result(ctx, result)
    record = flow.cur(ctx)
    assert record.check_from is None and not record.check_plan
    dates = [timezone.localdate() + timedelta(days=offset) for offset in (-30, 0, 30)]
    for when in dates:
        assert "verified first" in capa_services.check_refusal(
            record,
            capa_services.unfinished_count(record),
            capa_services.unverified_count(record),
            today=when,
        )
    flow.verify(ctx)
    record = flow.cur(ctx)
    for when in dates:
        refusal = capa_services.check_refusal(
            record,
            capa_services.unfinished_count(record),
            capa_services.unverified_count(record),
            today=when,
        )
        if result == "effective":
            assert refusal == ""
        else:
            assert "Check 1 found revision 1" in refusal
