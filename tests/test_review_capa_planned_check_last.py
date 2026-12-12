"""Round 5 regression tests for the length, storage and signing of a planned check."""

from datetime import timedelta
from urllib.parse import urlencode

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from accounts import kept
from nonconformance import capa_selectors
from nonconformance.models import Capa, CapaStatus
from nonconformance.tests import test_capa_pages as pages
from nonconformance.tests import test_capa_services as flow
from nonconformance.tests.conftest import PASSWORD
from nonconformance.tests.test_kept_typing import (
    browser_for,
    drawn_revision,
    end_open,
    kept_then_signed_in,
    marker,
)
from tests import test_review_capa_planned_check as prior
from tests import test_review_capa_planned_check_confirm as surfaces
from tests.test_review_capa_planned_check_final import events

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
quick_password_hasher = prior.quick_password_hasher
tech = prior.tech


def plan_text(length):
    # Keep a blank line and meaningful spaces before an internal line break.
    start = "Compare both shifts.  \n\nCheck receiving.\n"
    return start + "x" * (length - len(start) - 1) + "."


@pytest.mark.parametrize("surface", ["service", "page", "dialog"])
@pytest.mark.parametrize("ending", ["\r\n", "\r"], ids=["crlf", "lone-cr"])
@pytest.mark.parametrize("length", [2000, 2001])
def test_plan_text_limit_counts_each_line_break_once(ctx, client, surface, ending, length):
    expected = plan_text(length)
    submitted = expected.replace("\n", ending)
    day = timezone.localdate()
    before = flow.cur(ctx)
    original_row = flow.row(before)
    changes = events(ctx.capa, "capa.check_planned")
    assert len(expected) == length
    if surface == "service":
        if length == 2001:
            with pytest.raises(ValidationError) as refused:
                prior._review_plan(ctx, day, submitted)
            assert list(refused.value.message_dict) == ["check_plan"]
            assert "at most 2000 characters" in refused.value.message_dict["check_plan"][0]
        else:
            prior._review_plan(ctx, day, submitted)
    else:
        client.force_login(ctx.agent)
        url = prior.form_address(ctx, "check-plan")
        headers = {"X-VR-Form": "1", "HX-Request": "true"} if surface == "dialog" else {}
        drawn = client.get(url, headers=headers)
        assert drawn.status_code == 200
        assert int(drawn.context["form"]["check_plan"].field.widget.attrs["maxlength"]) == 2000
        data = {
            "reason": "Confirm the planned actions will work.",
            **pages.hidden_fields(drawn),
            "check_plan": submitted,
            "check_from": day.isoformat(),
        }
        # Send this representation verbatim, including a lone CR. A browser normally
        # converts a textarea value's line breaks before it posts the form.
        result = client.post(
            url, urlencode(data), content_type="application/x-www-form-urlencoded", headers=headers
        )
        if length == 2001:
            assert result.status_code == 200
            errors = result.context["form"].errors.as_data()
            assert set(errors) == {"check_plan"}
            [error] = errors["check_plan"]
            assert error.code == "max_length"
            assert error.params["show_value"] == length
        else:
            surfaces.assert_saved(result, surface)

    current = flow.cur(ctx)
    if length == 2001:
        assert flow.row(current) == original_row
        assert not changes.exists()
    else:
        assert (current.check_plan, current.check_from, current.revision) == (
            expected,
            day,
            before.revision + 1,
        )
        change = changes.get()
        assert (change.before["check_plan"], change.before["check_from"]) == ("", None)
        assert (change.after["check_plan"], change.after["check_from"]) == (
            expected,
            day.isoformat(),
        )
        assert change.actor_id == ctx.agent.pk


@pytest.mark.parametrize("surface", ["page", "dialog"])
def test_kept_plan_one_over_limit_can_be_corrected_and_saved_after_sign_in(ctx, surface):
    flow.to_implementing(ctx)
    before = flow.cur(ctx)
    changes = events(ctx.capa, "capa.check_planned")
    original = changes.get()
    address = prior.form_address(ctx, "check-plan")
    expected = plan_text(2000)
    values = {
        "check_plan": expected + "!",
        "check_from": before.check_from.isoformat(),
        "reason": "Include the receiving shift.  \nReview both logs.",
    }
    resumed, draft = kept_then_signed_in(ctx.agent, address, values)
    drawn = resumed.get(address)
    assert drawn_revision(drawn) == draft["v"] == before.revision
    restored = {name: drawn.context["form"][name].value() for name in values}
    assert restored == values
    refused = surfaces.send_form(resumed, address, surface, restored, drawn=drawn)
    assert refused.status_code == 200
    form = refused.context["form"]
    [error] = form.errors.as_data()["check_plan"]
    assert error.code == "max_length" and error.params["show_value"] == 2001
    assert changes.get() == original
    assert flow.rev(ctx) == before.revision
    retry = {name: form[name].value() for name in values}
    assert retry["check_plan"].replace("\r\n", "\n") == restored["check_plan"]
    retry["check_plan"] = retry["check_plan"].removesuffix("!")
    surfaces.assert_saved(
        surfaces.send_form(resumed, address, surface, retry, drawn=refused), surface
    )
    after = flow.cur(ctx)
    assert (after.check_plan, after.check_from, after.revision, after.plan_changed) == (
        expected,
        before.check_from,
        before.revision + 1,
        True,
    )
    change = changes.exclude(pk=original.pk).get()
    assert (change.before["check_plan"], change.after["check_plan"]) == (
        before.check_plan,
        expected,
    )
    assert (change.reason, change.actor_id) == (values["reason"], ctx.agent.pk)


def test_expired_native_post_restores_a_limit_length_crlf_plan_for_the_dialog(ctx):
    client = browser_for(ctx.agent)
    address = prior.form_address(ctx, "check-plan")
    drawn = client.get(address)
    expected = plan_text(2000)
    day = timezone.localdate().isoformat()
    revision = drawn_revision(drawn)
    data = {
        "reason": "Confirm the planned actions will work.",
        **pages.hidden_fields(drawn),
        kept.FIELD: marker(drawn)[0],
        "check_plan": expected.replace("\n", "\r\n"),
        "check_from": day,
    }
    end_open(ctx.agent)
    expired = client.post(
        address,
        urlencode(data),
        content_type="application/x-www-form-urlencoded",
        headers={"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"},
    )
    assert expired.status_code == 302
    changes = events(ctx.capa, "capa.check_planned")
    assert not changes.exists() and flow.rev(ctx) == revision
    client.force_login(ctx.agent)
    restored = client.get(address)
    assert drawn_revision(restored) == revision
    values = {
        name: restored.context["form"][name].value()
        for name in ("check_plan", "check_from", "reason")
    }
    assert (values["check_plan"].replace("\r\n", "\n"), values["check_from"]) == (expected, day)
    result = surfaces.send_form(client, address, "dialog", values, drawn=restored)
    surfaces.assert_saved(result, "dialog")
    assert flow.cur(ctx).check_plan == changes.get().after["check_plan"] == expected


def sign_plan_and_closing(ctx, client, expected, day, number):
    planned = {"what": expected, "from": day.isoformat()}
    flow.submit(ctx)
    client.force_login(ctx.lead)
    approval_url = prior.form_address(ctx, "approve")
    drawn = client.get(approval_url)
    assert drawn.context["capa"].check_plan == expected
    signed = client.post(
        approval_url,
        {
            "reason": "I reviewed the proposed actions.",
            **pages.hidden_fields(drawn),
            "confirm_username": drawn.wsgi_request.user.username,
            "confirm_password": PASSWORD,
        },
    )
    assert signed.status_code == 302
    approval = capa_selectors.approvals(ctx.capa)[0]
    assert approval.intact and approval.signed["record"]["effectiveness_check"] == planned
    if number == 1:
        flow.finish(ctx)
        flow.verify(ctx)
    flow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    flow.check(ctx)
    row = ctx.capa.checks.get(number=number)
    assert (row.plan_revision, row.planned, row.planned_from) == (number, expected, day)
    client.force_login(ctx.lead2)
    closing_url = prior.form_address(ctx, "close")
    drawn = client.get(closing_url)
    assert drawn.context["facts"]["planned_check"] == planned
    signed = client.post(
        closing_url,
        {
            **pages.hidden_fields(drawn),
            "note": "Both shifts checked.",
            "confirm_username": drawn.wsgi_request.user.username,
            "confirm_password": PASSWORD,
        },
    )
    assert signed.status_code == 302
    closing = capa_selectors.closings(ctx.capa)[0]
    assert (
        closing.number == number and closing.intact and closing.signed["planned_check"] == planned
    )
    return approval.signed, closing.signed


def test_old_line_endings_survive_date_edit_and_signing_until_plan_text_changes(ctx, client):
    today = timezone.localdate()
    tomorrow = today + timedelta(days=1)
    # Model a plan as a previous version could have stored it (2,000 raw characters).
    visible = plan_text(1999)
    legacy = visible.replace("\n\n", "\r\n\r")
    assert len(legacy) == 2000
    Capa.objects.filter(pk=ctx.capa.pk).update(check_plan=legacy, check_from=tomorrow)
    flow.investigate(ctx)
    ctx.action = flow.add(ctx)
    revision = flow.rev(ctx)
    changes = events(ctx.capa, "capa.check_planned")

    with pytest.raises(ValidationError, match="Change at least one detail"):
        prior._review_plan(ctx, tomorrow, visible.replace("\n", "\r\n"))
    assert flow.rev(ctx) == revision and not changes.exists()
    assert flow.cur(ctx).check_plan == legacy

    prior._review_plan(ctx, today, visible.replace("\n", "\r\n"))
    assert flow.cur(ctx).check_plan == legacy
    first = changes.get()
    assert (first.before["check_plan"], first.after["check_plan"]) == (legacy, legacy)
    assert (first.before["check_from"], first.after["check_from"]) == (
        tomorrow.isoformat(),
        today.isoformat(),
    )
    old_approval, old_closing = sign_plan_and_closing(ctx, client, legacy, today, 1)

    flow.reopen(ctx)
    revised = visible + "!"
    reason = "Extend the comparison."
    prior._review_plan(ctx, today, revised.replace("\n", "\r\n"), reason)
    current = flow.cur(ctx)
    assert current.check_plan == revised and current.plan_changed
    change = changes.exclude(pk=first.pk).get()
    assert (change.before["check_plan"], change.after["check_plan"]) == (legacy, revised)
    assert change.before["check_from"] == change.after["check_from"] == today.isoformat()
    assert (change.reason, change.actor_id) == (reason, ctx.agent.pk)
    sign_plan_and_closing(ctx, client, revised, today, 2)
    _, first_approval = capa_selectors.approvals(ctx.capa)
    _, first_closing = capa_selectors.closings(ctx.capa)
    assert first_approval.intact and first_approval.signed == old_approval
    assert first_closing.intact and first_closing.signed == old_closing
    assert list(ctx.capa.checks.order_by("number").values_list("planned", flat=True)) == [
        legacy,
        revised,
    ]
    detail = client.get(prior.form_address(ctx, "detail"))
    history = [
        entry
        for entry in detail.context["history"]
        if entry["title"] == "Effectiveness check planned"
    ]
    date_edit, text_edit = history
    assert date_edit["changes"] == [("Check from", tomorrow.isoformat(), today.isoformat())]
    assert text_edit["changes"] == [] and text_edit["reason"] == reason
    assert all(entry["detail"] == "" for entry in history)
