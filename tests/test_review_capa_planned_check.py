"""Independent regression tests of CAPA planning, recording and signing on synthetic data."""

import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from copy import copy
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from threading import Barrier
from time import monotonic, sleep

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import get_random_string

from accounts.models import User
from accounts.tests.test_confirm_identity import account_change
from core import signoffs
from core.models import AuditEvent, LabModule, SignOffMeaning
from nonconformance import capa_selectors, capa_services, signing
from nonconformance.models import Capa, CapaCheck, CapaClosing, CapaStatus, PlanApproval
from nonconformance.tests import conftest as nc_fixtures
from nonconformance.tests import test_capa_pages as pages
from nonconformance.tests import test_capa_planned_check as planned_suite
from nonconformance.tests import test_capa_services as workflow
from nonconformance.tests.conftest import CHECK_WHAT, PASSWORD
from nonconformance.tests.test_kept_typing import CHANGED, drawn_revision, kept_then_signed_in

pytestmark = pytest.mark.django_db

admin = nc_fixtures.admin
agent = nc_fixtures.agent
clinic = nc_fixtures.clinic
lead = nc_fixtures.lead
lead2 = nc_fixtures.lead2
make_user = nc_fixtures.make_user
module_on = nc_fixtures.module_on
no_role = nc_fixtures.no_role
plain_static_storage = nc_fixtures.plain_static_storage
portal = nc_fixtures.portal
quick_password_hasher = nc_fixtures.quick_password_hasher
tech = nc_fixtures.tech
ctx = workflow.ctx
helper = workflow.helper


def form_address(ctx, route):
    return reverse(f"nonconformance:capa-{route}", args=(ctx.capa.pk,))


def form_read(http, ctx, route):
    response = http.get(form_address(ctx, route))
    assert response.status_code == 200, route
    return response


def form_save(http, ctx, route, **changes):
    response = form_read(http, ctx, route)
    if "confirm_password" in changes:
        changes["confirm_username"] = response.wsgi_request.user.username
    saved = http.post(form_address(ctx, route), {**pages.hidden_fields(response), **changes})
    assert saved.status_code == 302, (route, saved.context["form"].errors if saved.context else "")
    assert saved.url == form_address(ctx, "detail")
    return saved


def second_reader(user):
    http = Client()
    http.force_login(user)
    return http


def record_state(ctx):
    current = workflow.cur(ctx)
    return (
        current.revision,
        current.status,
        current.approved_revision,
        current.plan_changed,
        current.check_plan,
        current.check_from,
        current.effectiveness,
        current.effectiveness_note,
        list(CapaCheck.objects.filter(capa=current).values_list("number", "note")),
        PlanApproval.objects.filter(capa=current).count(),
        CapaClosing.objects.filter(capa=current).count(),
        AuditEvent.objects.filter(
            object_type="nonconformance.capa", object_id=str(current.pk)
        ).count(),
    )


@pytest.mark.parametrize(
    "transition",
    [
        "sent",
        "returned",
        "approved",
        "in_check",
        "effective",
        "not_effective",
        "closed",
        "reopened",
    ],
)
def test_earlier_edit_to_the_check_keeps_typing_and_cannot_overwrite_later_work(
    client, ctx, transition
):
    workflow.investigate(ctx)
    ctx.action = workflow.add(ctx)
    workflow.plan_check(ctx)
    client.force_login(ctx.agent)
    other = second_reader(ctx.lead)
    drawn = form_read(client, ctx, "check-plan")

    form_save(other, ctx, "submit", note="The plan is ready for review.")
    if transition == "returned":
        form_save(other, ctx, "return", reason="Revise the sampling period.")
    elif transition != "sent":
        form_save(
            other,
            ctx,
            "approve",
            confirm_password=PASSWORD,
            reason="The proposal addresses the cause.",
        )
        if transition != "approved":
            workflow.finish(ctx)
            workflow.verify(ctx)
            form_save(
                other,
                ctx,
                "status",
                status="effectiveness_check",
                reason="All actions were verified.",
            )
            if transition != "in_check":
                result = "not_effective" if transition == "not_effective" else "effective"
                form_save(
                    second_reader(ctx.agent),
                    ctx,
                    "effectiveness",
                    result=result,
                    note="Counted dispatch slips.",
                )
            if transition in ("closed", "reopened"):
                form_save(
                    second_reader(ctx.lead2),
                    ctx,
                    "close",
                    note="Dispatch review complete.",
                    confirm_password=PASSWORD,
                )
            if transition == "reopened":
                form_save(other, ctx, "reopen", reason="An additional dispatch needs review.")

    before = record_state(ctx)
    typing = {
        "check_plan": "Compare dispatch slips each week.",
        "check_from": timezone.localdate().isoformat(),
    }
    answer = client.post(form_address(ctx, "check-plan"), {**pages.hidden_fields(drawn), **typing})
    assert answer.status_code == 200
    form = answer.context["form"]
    assert capa_services.STALE in form.non_field_errors()
    assert {name: form[name].value() for name in typing} == typing
    assert record_state(ctx) == before


@pytest.mark.parametrize(
    "transition", ["replanned", "effective", "not_effective", "action_returned"]
)
def test_open_recording_form_keeps_its_note_and_refuses_changed_work(client, ctx, transition):
    workflow.to_effectiveness(ctx)
    client.force_login(ctx.agent)
    other = second_reader(ctx.lead)
    drawn = form_read(client, ctx, "effectiveness")
    assert CHECK_WHAT in pages.main(drawn)
    if transition in ("effective", "not_effective"):
        form_save(other, ctx, "effectiveness", result=transition, note="Another review completed.")
    else:
        form_save(other, ctx, "status", status="implementing", reason="Further work is needed.")
        if transition == "replanned":
            form_save(
                other,
                ctx,
                "check-plan",
                check_plan="Compare the evening dispatch slips.",
                check_from=timezone.localdate(),
                reason="Cover the evening run.",
            )
            form_save(other, ctx, "submit", note="The plan is ready for review.")
            form_save(
                second_reader(ctx.lead2),
                ctx,
                "approve",
                confirm_password=PASSWORD,
                reason="The proposal addresses the cause.",
            )
            form_save(
                other,
                ctx,
                "status",
                status="effectiveness_check",
                reason="All actions were verified.",
            )
        else:
            new_action = workflow.add(ctx, description="Review the evening run.")
            form_save(other, ctx, "submit", note="The plan is ready for review.")
            form_save(
                other,
                ctx,
                "approve",
                confirm_password=PASSWORD,
                reason="The proposal addresses the cause.",
            )
            workflow.finish(ctx, action=new_action)
            workflow.verify(
                ctx,
                action=new_action,
                actor=ctx.lead,
                result="not_verified",
                note="The evening dispatch is missing.",
            )
            new_action.refresh_from_db()
            assert new_action.state == "open" and new_action.returned_by_id == ctx.lead.pk

    before = record_state(ctx)
    note = "Counted twelve dispatch slips."
    response = client.post(
        form_address(ctx, "effectiveness"),
        {**pages.hidden_fields(drawn), "note": note, "result": "effective"},
    )
    assert response.status_code == 200
    form = response.context["form"]
    assert capa_services.STALE in form.non_field_errors()
    assert form["note"].value() == note and form["result"].value() == "effective"
    assert record_state(ctx) == before


@pytest.mark.parametrize("transition", ["replanned", "recorded"])
def test_old_approval_cannot_sign_a_different_planned_check(client, ctx, transition):
    workflow.to_plan_approval(ctx)
    client.force_login(ctx.lead)
    other = second_reader(ctx.lead2)
    drawn = form_read(client, ctx, "approve")
    assert CHECK_WHAT in pages.main(drawn)
    new_check = "Compare count sheets from both shifts."
    new_day = timezone.localdate() + timedelta(days=1)
    if transition == "replanned":
        form_save(other, ctx, "return", reason="Include the evening run.")
        form_save(
            other,
            ctx,
            "check-plan",
            reason="Verify the updated procedure.",
            check_plan=new_check,
            check_from=new_day,
        )
        form_save(other, ctx, "submit", note="The plan is ready for review.")
    else:
        form_save(
            other,
            ctx,
            "approve",
            confirm_password=PASSWORD,
            reason="The proposal addresses the cause.",
        )
        workflow.finish(ctx)
        workflow.verify(ctx)
        form_save(
            other, ctx, "status", status="effectiveness_check", reason="All actions were verified."
        )
        form_save(other, ctx, "effectiveness", result="not_effective", note="Slips still differ.")

    before = record_state(ctx)
    answer = client.post(
        form_address(ctx, "approve"),
        {
            "reason": "I reviewed the proposed actions.",
            **pages.hidden_fields(drawn),
            "confirm_username": ctx.lead.username,
            "confirm_password": PASSWORD,
        },
    )
    assert answer.status_code == 200 and answer.context["refused"] == capa_services.STALE
    assert record_state(ctx) == before
    if transition == "replanned":
        assert new_check in pages.main(answer) and new_day.isoformat() in pages.main(answer)
        current, earlier = pages.main(answer).split("Changes since the last signature", 1)
        assert CHECK_WHAT not in current and CHECK_WHAT in earlier
        assert (
            pages.hidden_fields(answer)["shown_digest"]
            != pages.hidden_fields(drawn)["shown_digest"]
        )
        signed = client.post(
            form_address(ctx, "approve"),
            {
                "reason": "I reviewed the proposed actions.",
                **pages.hidden_fields(answer),
                "confirm_username": ctx.lead.username,
                "confirm_password": PASSWORD,
            },
        )
        assert signed.status_code == 302
        [approval] = capa_selectors.approvals(workflow.cur(ctx))
        assert approval.intact
        assert approval.signed["record"]["effectiveness_check"] == {
            "what": new_check,
            "from": new_day.isoformat(),
        }
    else:
        assert "Sign approval" not in pages.main(answer)
        assert answer.context["unavailable"]


@pytest.mark.parametrize("transition", ["effective", "not_effective", "moved_back"])
def test_an_open_closing_sees_a_new_check_or_status_before_it_can_be_signed(
    client, ctx, transition
):
    workflow.to_checked(ctx)
    client.force_login(ctx.lead2)
    other = second_reader(ctx.agent)
    drawn = form_read(client, ctx, "close")
    first = drawn.context["facts"]["effectiveness"]["note"]
    assert first in pages.main(drawn)
    assert drawn.context["facts"]["earlier_checks"] == []
    last = "A second count used the dispatch register."
    if transition == "moved_back":
        form_save(other, ctx, "status", status="implementing", reason="Further work is needed.")
    else:
        form_save(other, ctx, "effectiveness", result=transition, note=last)

    before = record_state(ctx)
    note = "Dispatch counts reconciled."
    answer = client.post(
        form_address(ctx, "close"),
        {
            **pages.hidden_fields(drawn),
            "note": note,
            "confirm_username": ctx.lead2.username,
            "confirm_password": PASSWORD,
        },
    )
    assert answer.status_code == 200 and answer.context["refused"] == capa_services.STALE
    assert record_state(ctx) == before
    assert answer.context["form"]["note"].value() == note
    if transition != "effective":
        assert answer.context["unavailable"] and "Sign and close" not in pages.main(answer)
        return
    shown = answer.context["facts"]
    assert shown["effectiveness"]["note"] == last
    assert [(row["number"], row["note"]) for row in shown["earlier_checks"]] == [(1, first)]
    assert all(value in pages.main(answer) for value in (CHECK_WHAT, first, last))
    signed = client.post(
        form_address(ctx, "close"),
        {
            **pages.hidden_fields(answer),
            "note": note,
            "confirm_username": ctx.lead2.username,
            "confirm_password": PASSWORD,
        },
    )
    assert signed.status_code == 302
    [closing] = capa_selectors.closings(workflow.cur(ctx))
    assert closing.intact
    assert closing.signed == {**shown, "closing": {"number": 1, "note": note}}


@pytest.mark.parametrize(
    "already_open", [False, True], ids=["first-eligible-day", "already-eligible"]
)
def test_recording_uses_the_laboratory_day_at_submission(
    client, ctx, settings, monkeypatch, already_open
):
    settings.TIME_ZONE = "America/New_York"
    before_midnight = datetime(2027, 1, 5, 4, 59, 59, tzinfo=UTC)
    after_midnight = before_midnight + timedelta(seconds=2)
    clock = [before_midnight]
    monkeypatch.setattr(timezone, "now", lambda: clock[0])
    workflow.investigate(ctx)
    ctx.action = workflow.add(ctx)
    due = timezone.localdate(after_midnight) if not already_open else timezone.localdate()
    capa_services.plan_check(
        reason="Confirm the planned actions will work.",
        actor=ctx.agent,
        capa=ctx.capa,
        expected_revision=workflow.rev(ctx),
        check_plan=CHECK_WHAT,
        check_from=due,
    )
    workflow.submit(ctx)
    workflow.approve(ctx)
    workflow.finish(ctx)
    workflow.verify(ctx)
    workflow.status(ctx, "effectiveness_check")
    client.force_login(ctx.agent)
    url = form_address(ctx, "effectiveness")
    opening = client.get(url)
    assert opening.status_code == (200 if already_open else 302)
    assert not CapaCheck.objects.filter(capa=ctx.capa).exists()
    clock[0] = after_midnight
    drawn = opening if already_open else form_read(client, ctx, "effectiveness")
    saved = client.post(
        url, {**pages.hidden_fields(drawn), "result": "not_effective", "note": "Count differed."}
    )
    assert saved.status_code == 302
    row = CapaCheck.objects.get(capa=ctx.capa)
    assert row.planned_from == due and row.checked_at == after_midnight
    assert capa_services.check_day(row) == timezone.localdate(after_midnight)


def test_history_names_checks_without_copying_their_free_text_into_history_or_logs(
    client, ctx, caplog
):
    caplog.set_level(logging.INFO)
    client.force_login(ctx.agent)
    marker = "Synthetic dispatch review marker"
    note = "Synthetic result note marker"
    due = timezone.localdate()
    form_save(
        client,
        ctx,
        "check-plan",
        reason="Verify the updated procedure.",
        check_plan=marker,
        check_from=due,
    )
    workflow.to_effectiveness(ctx)
    form_save(client, ctx, "effectiveness", result="not_effective", note=note)
    detail = client.get(form_address(ctx, "detail"))
    assert detail.status_code == 200
    body, history = pages.main(detail).split('id="history-heading"', 1)
    assert marker in body and note in body
    assert "Effectiveness check planned" in history and "Check 1: Not effective" in history
    assert "Check from" in history and due.isoformat() in history
    assert marker not in history and note not in history
    assert "lab_ops.request" in caplog.text
    assert marker not in caplog.text and note not in caplog.text
    events = AuditEvent.objects.filter(
        object_type="nonconformance.capa", object_id=str(ctx.capa.pk)
    )
    planned = events.get(action="capa.check_planned")
    assert planned.before["check_plan"] == "" and planned.after["check_plan"] == marker
    recorded = events.get(action="capa.effectiveness_recorded")
    assert (recorded.after["check"], recorded.after["result"], recorded.actor_id) == (
        1,
        "not_effective",
        ctx.agent.pk,
    )
    assert CapaCheck.objects.get(capa=ctx.capa).note == note


def test_a_text_only_edit_of_a_past_date_is_described_as_valid(client, ctx, monkeypatch):
    client.force_login(ctx.agent)
    planned_day = timezone.localdate()
    form_save(
        client,
        ctx,
        "check-plan",
        reason="Verify the updated procedure.",
        check_plan=CHECK_WHAT,
        check_from=planned_day,
    )
    next_day = timezone.now() + timedelta(days=1)
    monkeypatch.setattr(timezone, "now", lambda: next_day)
    client.force_login(ctx.agent)
    drawn = form_read(client, ctx, "check-plan")
    form_save(
        client,
        ctx,
        "check-plan",
        check_plan="Compare the afternoon run as well.",
        reason="Include the afternoon run.",
        check_from=planned_day,
    )
    assert workflow.cur(ctx).check_from == planned_day
    hint = drawn.context["form"].fields["check_from"].help_text
    assert "Today or later." not in hint.split(". "), (
        "The date hint states an unconditional limit on a date the form just accepted.",
        hint,
    )


def test_closing_rereads_a_checker_named_only_in_an_earlier_check(client, ctx, make_user):
    checker = make_user("early-reviewer", "supervisor", first_name="Rowan", last_name="Lane")
    administrator = make_user("review-admin", "admin", is_staff=True, is_superuser=True)
    workflow.to_effectiveness(ctx)
    workflow.check(ctx, actor=checker)
    workflow.check(ctx, actor=ctx.agent)
    client.force_login(ctx.lead2)
    drawn = form_read(client, ctx, "close")
    assert drawn.context["facts"]["earlier_checks"][0]["by"]["name"] == "Rowan Lane"
    revision = workflow.rev(ctx)
    assert (
        account_change(second_reader(administrator), checker, last_name="Dale").status_code == 302
    )
    assert workflow.rev(ctx) == revision
    reply = client.post(
        form_address(ctx, "close"),
        {
            **pages.hidden_fields(drawn),
            "note": "Both counts reconciled.",
            "confirm_username": ctx.lead2.username,
            "confirm_password": PASSWORD,
        },
    )
    assert reply.status_code == 200
    assert reply.context["refused"] == signing.SIGNED_CHANGED
    assert not CapaClosing.objects.filter(capa=ctx.capa).exists()
    facts, history = pages.main(reply).split("Changes since the last signature", 1)
    assert "Rowan Dale" in facts and "Rowan Lane" not in facts
    assert "Rowan Lane" in history  # The earlier history entry retains the name used then.
    assert reply.context["form"]["note"].value() == "Both counts reconciled."
    signed = client.post(
        form_address(ctx, "close"),
        {
            **pages.hidden_fields(reply),
            "note": "Both counts reconciled.",
            "confirm_username": ctx.lead2.username,
            "confirm_password": PASSWORD,
        },
    )
    assert signed.status_code == 302
    [closing] = capa_selectors.closings(workflow.cur(ctx))
    assert closing.intact and closing.signed["earlier_checks"][0]["by"]["name"] == "Rowan Dale"


# Route visibility, roles and session limits

REVIEW_AUDIENCES = (
    "anonymous",
    "inactive",
    "no_role",
    "portal",
    "agent",
    "other_owner",
    "manager",
    "tech",
    "helper",
    "lead",
    "admin",
)
REVIEW_ROUTES = (
    "capa-detail",
    "capa-check-plan",
    "capa-status",
    "capa-submit",
    "capa-approve",
    "capa-effectiveness",
    "capa-close",
)


def review_sign_in(client, ctx, make_user, audience):
    if audience == "anonymous":
        return
    if audience == "inactive":
        user = make_user("former-staff", "supervisor", is_active=False)
    elif audience == "manager":
        user = make_user("account-manager", "account_manager")
    elif audience == "other_owner":
        user = make_user("other-capa-owner", "client_services")
        capa_services.raise_capa(
            actor=ctx.lead,
            title="A second CAPA",
            problem="Separate synthetic review.",
            origin="trend",
            owner=user,
        )
    else:
        user = getattr(ctx, audience)
    client.force_login(user)


def review_other_capa(ctx, title):
    other = copy(ctx)
    other.capa = capa_services.raise_capa(
        actor=ctx.capa.raised_by,
        title=title,
        problem="Separate synthetic review.",
        origin="trend",
        owner=ctx.agent,
    )
    return other


@pytest.fixture
def review_routes_ready(ctx):
    """Each addressed record offers that operation when the actor is allowed."""
    waiting = review_other_capa(ctx, "Plan awaiting approval")
    workflow.to_plan_approval(waiting)
    checked = review_other_capa(ctx, "Completed check awaiting closure")
    workflow.to_checked(checked)
    # Exercise closure independently of the check submitted by this same reader.
    closing = review_other_capa(ctx, "Independent review awaiting closure")
    workflow.to_checked(closing)
    workflow.investigate(ctx)
    ctx.action = workflow.add(ctx)
    workflow.plan_check(ctx)
    return {
        "capa-detail": (checked.capa, {}),
        "capa-check-plan": (
            ctx.capa,
            {
                "check_plan": "Compare the next receiving sheets.",
                "reason": "Verify the new procedure.",
                "check_from": timezone.localdate().isoformat(),
            },
        ),
        "capa-status": (
            ctx.capa,
            {"status": CapaStatus.INVESTIGATING, "reason": "Begin the review."},
        ),
        "capa-submit": (ctx.capa, {"note": "Please review the receiving check."}),
        "capa-approve": (
            waiting.capa,
            {"confirm_password": PASSWORD, "reason": "The proposal addresses the cause."},
        ),
        "capa-effectiveness": (
            checked.capa,
            {
                "result": "effective",
                "note": "Receiving sheets agree.",
            },
        ),
        "capa-close": (
            closing.capa,
            {
                "note": "Receiving review complete.",
                "confirm_password": PASSWORD,
            },
        ),
    }


def review_access_status(audience, route):
    if audience in ("anonymous", "inactive"):
        return 302
    if audience in ("no_role", "portal"):
        return 403
    if route == "capa-detail" or audience in ("admin", "lead"):
        return 200
    if audience == "agent" and route not in ("capa-approve", "capa-close"):
        return 200
    return 403


@pytest.mark.parametrize("audience", REVIEW_AUDIENCES)
def test_review_capa_get_head_and_post_in_actionable_states(
    client,
    ctx,
    make_user,
    review_routes_ready,
    audience,
):
    review_sign_in(client, ctx, make_user, audience)
    for route, (capa, values) in review_routes_ready.items():
        capa.refresh_from_db()
        before = capa.revision
        address = reverse(f"nonconformance:{route}", args=[capa.pk])
        detail = reverse("nonconformance:capa-detail", args=[capa.pk])
        expected = review_access_status(audience, route)
        response = client.get(address)
        assert response.status_code == expected, (audience, route, "GET")
        assert client.head(address).status_code == expected, (audience, route, "HEAD")
        payload = {"expected_revision": before, **values}
        if expected == 200:
            if route == "capa-detail":
                assert "Checked a month of samples." in response.content.decode()
            else:
                payload.update(pages.hidden_fields(response))
                if "confirm_password" in payload:
                    payload["confirm_username"] = response.wsgi_request.user.username
        posted = client.post(address, payload)
        if expected == 200 and route != "capa-detail":
            assert posted.status_code == 302 and posted.url == detail, (audience, route)
            capa.refresh_from_db()
            assert capa.revision == before + 1, (audience, route)
        else:
            assert posted.status_code == expected, (audience, route, "POST")
            if expected == 302:
                assert posted.url.startswith(reverse("account_login"))
            capa.refresh_from_db()
            assert capa.revision == before


@pytest.mark.parametrize("audience", REVIEW_AUDIENCES)
def test_review_capa_missing_records_and_disabled_module(client, ctx, make_user, audience):
    review_sign_in(client, ctx, make_user, audience)
    missing = Capa.objects.latest("pk").pk + 1
    if audience in ("anonymous", "inactive"):
        missing_status = 302
    elif audience in ("no_role", "portal"):
        missing_status = 403
    else:
        missing_status = 404
    for disabled, record_id, expected in [
        (False, missing, missing_status),
        (True, ctx.capa.pk, 404),
    ]:
        if disabled:
            LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
        for route in REVIEW_ROUTES:
            address = reverse(f"nonconformance:{route}", args=[record_id])
            for method in ("get", "head", "post"):
                response = getattr(client, method)(address)
                assert response.status_code == expected, (audience, route, method, disabled)
                if expected == 302:
                    assert response.url.startswith(reverse("account_login"))


@pytest.mark.parametrize("changed", [False, True], ids=["unchanged", "submitted-while-away"])
def test_review_plan_typing_survives_a_session_limit(ctx, changed):
    workflow.to_implementing(ctx)
    capa = workflow.cur(ctx)
    address = reverse("nonconformance:capa-check-plan", args=[capa.pk])
    data = {
        "check_plan": "Compare the next twenty receiving sheets.",
        "check_from": (timezone.localdate() + timedelta(days=7)).isoformat(),
        "reason": "Allow a full week of receipts.",
    }
    resumed, saved_draft = kept_then_signed_in(ctx.agent, address, data)
    assert saved_draft["v"] == capa.revision
    if changed:
        capa_services.plan_check(
            actor=ctx.lead,
            capa=capa,
            expected_revision=capa.revision,
            check_plan="Review the next two dispatches.",
            check_from=timezone.localdate(),
            reason="Follow the dispatch route.",
        )
        workflow.submit(ctx)
    current = workflow.cur(ctx)
    restored = resumed.get(address)
    assert restored.status_code == 200
    assert (CHANGED in restored.content.decode()) is changed
    revision = drawn_revision(restored)
    assert revision == capa.revision
    form = restored.context["form"]
    posted_values = {name: form[name].value() for name in data}
    assert posted_values == data
    result = resumed.post(address, {**posted_values, "expected_revision": revision})
    after = workflow.cur(ctx)
    if changed:
        assert result.status_code == 200
        assert capa_services.STALE in result.context["form"].non_field_errors()
        assert (after.revision, after.check_plan) == (current.revision, current.check_plan)
    else:
        assert result.status_code == 302
        assert after.check_plan == data["check_plan"]
        assert after.check_from.isoformat() == data["check_from"]
        assert after.plan_changed


@pytest.mark.parametrize("former", ["owner", "supervisor"])
def test_review_plan_drawn_before_workers_change_cannot_be_saved(client, ctx, former):
    worker = ctx.agent if former == "owner" else ctx.lead
    client.force_login(worker)
    address = reverse("nonconformance:capa-check-plan", args=[ctx.capa.pk])
    form = client.get(address)
    assert form.status_code == 200
    posted = {
        "reason": "Confirm the planned actions will work.",
        **pages.hidden_fields(form),
        "check_plan": "Reconcile the next delivery.",
        "check_from": timezone.localdate().isoformat(),
    }
    if former == "owner":
        supervisor = Client()
        supervisor.force_login(ctx.lead2)
        assignment = reverse("nonconformance:capa-owner", args=[ctx.capa.pk])
        transferred = supervisor.post(
            assignment,
            {
                **pages.hidden_fields(supervisor.get(assignment)),
                "owner": ctx.helper.pk,
                "reason": "Assign the covering colleague.",
            },
        )
        assert transferred.status_code == 302
        assert workflow.cur(ctx).owner_id == ctx.helper.pk
    else:
        worker.groups.set(ctx.tech.groups.all())
    before = workflow.cur(ctx)
    result = client.post(address, posted)
    if former == "owner":
        assert result.status_code == 200
        assert capa_services.STALE in result.context["form"].non_field_errors()
        assert result.context["form"]["check_plan"].value() == posted["check_plan"]
    else:
        assert result.status_code == 403
    after = workflow.cur(ctx)
    assert (after.revision, after.check_plan, after.check_from) == (
        before.revision,
        before.check_plan,
        before.check_from,
    )
    assert client.get(address).status_code == 403


# Recording and plan revisions


def _review_plan(ctx, on, what, reason="Check the revised procedure."):
    record = workflow.cur(ctx)
    return capa_services.plan_check(
        actor=ctx.agent,
        capa=record,
        expected_revision=record.revision,
        check_plan=what,
        check_from=on,
        reason=reason,
    )


def _review_result_fields(record):
    return (
        record.effectiveness,
        record.effectiveness_note,
        record.effectiveness_checked_by_id,
        record.effectiveness_checked_at,
    )


@pytest.mark.parametrize("result", ["effective", "not_effective"])
def test_either_result_waits_for_lab_midnight_and_records_that_day(
    ctx, monkeypatch, settings, result
):
    settings.TIME_ZONE = "America/New_York"
    on = date(2027, 1, 6)
    just_before = datetime(2027, 1, 6, 4, 59, 59, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: just_before)
    _review_plan(ctx, on, "Read the synthetic calibration log.")
    workflow.to_effectiveness(ctx)
    assert workflow.cur(ctx).status == CapaStatus.EFFECTIVENESS_CHECK
    before = workflow.rev(ctx)
    with pytest.raises(ValidationError, match="The check can be done from 2027-01-06"):
        workflow.check(ctx, result)
    assert workflow.rev(ctx) == before
    assert not CapaCheck.objects.filter(capa=ctx.capa).exists()

    midnight = just_before + timedelta(seconds=1)
    monkeypatch.setattr(timezone, "now", lambda: midnight)
    workflow.check(ctx, result, note="Reviewed the synthetic calibration log.")
    row = CapaCheck.objects.get(capa=ctx.capa)
    assert (row.planned_from, row.checked_at, row.result) == (on, midnight, result)
    assert capa_services.check_day(row) == on
    assert workflow.rev(ctx) == before + 1


@pytest.mark.django_db(transaction=True)
def test_two_recorders_of_one_revision_keep_one_check_and_one_event(ctx):
    workflow.to_checked(ctx)
    both_ready = Barrier(2)
    initial_revision = workflow.rev(ctx)

    def record(actor):
        try:
            drawn = Capa.objects.get(pk=ctx.capa.pk)
            both_ready.wait(timeout=10)
            try:
                capa_services.record_effectiveness(
                    actor=actor,
                    capa=drawn,
                    expected_revision=drawn.revision,
                    result="effective",
                    note=f"Second reading by {actor.username}.",
                )
            except ValidationError as exc:
                assert exc.messages == [capa_services.STALE]
                return None
            return actor.pk
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as workers:
        futures = [workers.submit(record, actor) for actor in (ctx.agent, ctx.lead)]
        results = [future.result(timeout=30) for future in futures]
    assert results.count(None) == 1
    winner = next(pk for pk in results if pk is not None)
    latest = CapaCheck.objects.get(capa=ctx.capa, number=2)
    assert latest.checked_by_id == winner
    assert list(ctx.capa.checks.values_list("number", flat=True)) == [1, 2]
    saved = workflow.cur(ctx)
    assert saved.revision == initial_revision + 1
    assert _review_result_fields(saved) == (
        latest.result,
        latest.note,
        latest.checked_by_id,
        latest.checked_at,
    )
    events = AuditEvent.objects.filter(
        action="capa.effectiveness_recorded", object_id=str(ctx.capa.pk)
    )
    assert sorted(events.values_list("after__check", flat=True)) == [1, 2]
    assert events.get(after__check=2).actor_id == winner

    workflow.check(ctx, actor=ctx.lead, note="The next fresh reading.")
    assert list(ctx.capa.checks.values_list("number", flat=True)) == [1, 2, 3]


@pytest.mark.parametrize("leave", ["status", "reopen"])
def test_leaving_an_effective_round_preserves_its_row_and_needs_a_fresh_result(ctx, leave):
    workflow.to_checked(ctx)
    previous = ctx.capa.checks.values().get()
    if leave == "reopen":
        workflow.close(ctx)
        workflow.reopen(ctx)
    else:
        workflow.status(ctx, CapaStatus.IMPLEMENTING)
    returned = workflow.cur(ctx)
    assert returned.status == CapaStatus.IMPLEMENTING
    assert _review_result_fields(returned) == ("", "", None, None)
    assert ctx.capa.checks.values().get() == previous

    # The previous check succeeded, so replanning on that same date is allowed.
    changed = _review_plan(
        ctx, previous["planned_from"], "Review an additional sample.", "Widen the sample."
    )
    assert changed.plan_changed
    with pytest.raises(ValidationError, match="not approved"):
        workflow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    workflow.submit(ctx)
    workflow.approve(ctx)
    workflow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    with pytest.raises(ValidationError, match="found it effective first"):
        workflow.close(ctx)
    workflow.check(ctx, note="The wider sample passed.")
    assert ctx.capa.checks.get(number=2).plan_revision == 2
    assert ctx.capa.checks.values().get(number=1) == previous
    assert workflow.close(ctx).status == CapaStatus.CLOSED


def _review_migrated_result(ctx, result):
    # The state produced by migration 0008 from a pre-verification CAPA with a done action.
    # Build the old approval with its original fields, with no check in the signed plan.
    workflow.investigate(ctx)
    ctx.action = workflow.add(ctx)
    capa = workflow.cur(ctx)
    facts = capa_services.signed_facts(capa, capa_services.plan_actions(capa), 1)
    del facts["effectiveness_check"]
    with transaction.atomic():
        approval = signoffs.sign(
            signer=ctx.lead,
            meaning=SignOffMeaning.APPROVED,
            record_type=capa_services.SIGNED_RECORD,
            record_id=capa.pk,
            facts=facts,
        )
        PlanApproval.objects.create(capa=capa, number=1, sign_off_id=approval.pk)
        Capa.objects.filter(pk=capa.pk).update(
            status=CapaStatus.IMPLEMENTING, approved_revision=1, plan_changed=False
        )
        capa.actions.filter(pk=ctx.action.pk).update(state="open", approved_in=1)
    workflow.finish(ctx)
    values = dict(
        effectiveness=result,
        effectiveness_note="Previous synthetic observation.",
        effectiveness_checked_by=ctx.lead,
        effectiveness_checked_at=timezone.now(),
    )
    Capa.objects.filter(pk=ctx.capa.pk).update(
        status=CapaStatus.EFFECTIVENESS_CHECK, check_plan="", check_from=None, **values
    )
    # The columns written without a row: migration 0008's capa_check_kept trigger keeps them as
    # check 1, as the migration's copy of a current check would be (adopted after round 1).
    row = CapaCheck.objects.get(capa=ctx.capa, number=1)
    assert (row.plan_revision, row.planned, row.planned_from) == (1, "", None)
    assert (row.result, row.note, row.checked_by_id, row.checked_at) == (
        result,
        values["effectiveness_note"],
        ctx.lead.pk,
        values["effectiveness_checked_at"],
    )
    return row


def test_returning_a_preverification_action_clears_only_the_current_round(ctx):
    previous = _review_migrated_result(ctx, "effective")
    with pytest.raises(ValidationError, match="verified first"):
        workflow.check(ctx)
    workflow.verify(ctx, result="not_verified", note="Repeat the synthetic inspection.")
    returned = workflow.cur(ctx)
    assert returned.status == CapaStatus.IMPLEMENTING
    assert _review_result_fields(returned) == ("", "", None, None)
    assert list(ctx.capa.checks.all()) == [previous]
    with pytest.raises(ValidationError, match="Finish its open actions"):
        workflow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    workflow.finish(ctx)
    workflow.verify(ctx)
    workflow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    with pytest.raises(ValidationError, match="found it effective first"):
        workflow.close(ctx)
    workflow.check(ctx, note="Reviewed the corrected inspection.")
    assert list(ctx.capa.checks.values_list("number", "planned", "planned_from")) == [
        (1, "", None),
        (2, "", None),
    ]
    assert workflow.close(ctx).status == CapaStatus.CLOSED


def test_a_migrated_failed_current_result_requires_replanning_before_the_next_check(ctx):
    failed = _review_migrated_result(ctx, "not_effective")
    workflow.verify(ctx)
    assert workflow.cur(ctx).effectiveness == "not_effective"
    for result in ("effective", "not_effective"):
        with pytest.raises(ValidationError, match="move it back to Implementing"):
            workflow.check(ctx, result)
    workflow.status(ctx, CapaStatus.IMPLEMENTING)
    assert _review_result_fields(workflow.cur(ctx)) == ("", "", None, None)
    with pytest.raises(ValidationError, match="change the plan and have it approved"):
        workflow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    today = capa_services.check_day(failed)
    with pytest.raises(ValidationError, match="Choose a day after"):
        _review_plan(ctx, today, "Review an additional sample.", "Try again.")
    _review_plan(ctx, today + timedelta(days=1), "Review an additional sample.", "Try again.")
    workflow.submit(ctx)
    workflow.approve(ctx)
    workflow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    assert list(ctx.capa.checks.all()) == [failed]


def test_legacy_detail_gives_consistent_instructions_after_a_failed_check(ctx, client):
    _review_migrated_result(ctx, "not_effective")
    workflow.verify(ctx)
    client.force_login(ctx.agent)
    response = client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk]))
    assert response.status_code == 200
    assert not response.context["can_check"]
    content = response.content.decode()
    assert "move it back to Implementing and change the plan" in content
    assert "its check can be recorded whenever it is in Effectiveness check" not in content


def test_next_actual_check_is_planned_after_failure_even_if_approved_twice(ctx, monkeypatch):
    # Two revisions are approved while no second check has been performed. Only the
    # approved schedule changed in between; the last actual observation is still today's failure.
    now = datetime(2027, 1, 5, 15, 0, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: now)
    workflow.to_effectiveness(ctx)
    workflow.check(ctx, "not_effective", "One discrepancy in the sample.")
    failed = CapaCheck.objects.get(capa=ctx.capa)
    today = capa_services.check_day(failed)
    _review_plan(ctx, today + timedelta(days=1), "Review more synthetic examples.", "Widen scope.")
    workflow.submit(ctx)
    assert workflow.approve(ctx).approved_revision == 2
    assert list(ctx.capa.checks.all()) == [failed]
    try:
        _review_plan(ctx, today, "Review the larger sample today.", "The sample is ready.")
        workflow.submit(ctx)
        assert workflow.approve(ctx).approved_revision == 3
        workflow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
        workflow.check(ctx, note="Second observation of the larger sample.")
    except ValidationError as refusal:
        assert any("after" in message or "later" in message for message in refusal.messages)
        assert list(ctx.capa.checks.all()) == [failed]
        return
    next_check = ctx.capa.checks.get(number=2)
    assert failed.plan_revision == 1 and next_check.plan_revision == 3
    assert capa_services.check_day(next_check) > today


def test_prior_approved_changes_do_not_count_as_the_new_plan_after_a_failure(ctx):
    workflow.to_implementing(ctx)
    on = workflow.cur(ctx).check_from
    _review_plan(ctx, on, "Review the synthetic figures twice.", "Add another reading.")
    workflow.submit(ctx)
    assert workflow.approve(ctx).approved_revision == 2
    workflow.finish(ctx)
    workflow.verify(ctx)
    workflow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    workflow.check(ctx, "not_effective", "The repeat readings differ.")
    failed = ctx.capa.checks.get()
    assert failed.plan_revision == 2
    with pytest.raises(ValidationError, match="change the plan and have it approved first"):
        workflow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    workflow.add(ctx, description="Review the procedure.")
    assert workflow.cur(ctx).plan_changed
    with pytest.raises(ValidationError, match="later day"):
        workflow.submit(ctx)
    with pytest.raises(ValidationError, match="Choose a day after"):
        _review_plan(ctx, on, "Review both readings and the procedure.", "After discrepancies.")
    _review_plan(ctx, on + timedelta(days=1), "Review the new procedure.", "After discrepancies.")
    workflow.submit(ctx)
    assert workflow.approve(ctx).approved_revision == 3


def test_candidate_next_day_fixture_stores_its_second_check_on_the_planned_day(ctx, monkeypatch):
    # The candidate's helper explicitly describes a second check made the following day.
    now = datetime(2027, 1, 5, 15, 0, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: now)
    planned_suite.second_round(ctx, monkeypatch)
    first, second = ctx.capa.checks.all()
    assert second.planned_from == capa_services.check_day(first) + timedelta(days=1)
    assert capa_services.check_day(second) == second.planned_from


# Stored records, migration 0008 and demonstration data

RECORDS_PREVIOUS = [("nonconformance", "0007_capa_evidence")]


@pytest.fixture
def records_supervisor(db):
    account = User.objects.create_user("records-reviewer", "records-reviewer@example.invalid")
    account.groups.add(Group.objects.get_or_create(name="supervisor")[0])
    LabModule.objects.update_or_create(key="nonconformance", defaults={"is_enabled": True})
    return account


def records_capa_fields(account):
    return {
        "title": "Courier handover review",
        "problem": "Example couriers used an old handover sheet.",
        "origin": "trend",
        "raised_by_id": account.pk,
        "owner_id": account.pk,
    }


def previous_capa_model():
    graph = MigrationExecutor(connection).loader
    return graph.project_state(RECORDS_PREVIOUS).apps.get_model("nonconformance", "Capa")


@pytest.mark.django_db
def test_previous_worker_can_still_open_a_capa_after_the_migration(records_supervisor):
    previous = previous_capa_model()
    record = previous.objects.create(**records_capa_fields(records_supervisor))
    current = Capa.objects.get(pk=record.pk)
    assert (current.check_plan, current.check_from) == ("", None)


@pytest.mark.parametrize("result", ["effective", "not_effective"])
@pytest.mark.django_db
def test_legacy_worker_check_recorded_after_backfill_is_kept(records_supervisor, result):
    record = Capa.objects.create(
        **records_capa_fields(records_supervisor), status="effectiveness_check", approved_revision=1
    )
    # Model and columns written by 0007's record_effectiveness on a still-serving worker.
    previous = previous_capa_model().objects.get(pk=record.pk)
    previous.effectiveness = result
    previous.effectiveness_note = f"Courier sheet review: {result}."
    previous.effectiveness_checked_by_id = records_supervisor.pk
    previous.effectiveness_checked_at = timezone.now()
    previous.revision += 1
    previous.save()

    record.refresh_from_db()
    if result == "not_effective":
        assert capa_services.check_refusal(record, 0, 0), "Another check of revision 1 was offered."
    assert list(record.checks.values_list("number", "plan_revision", "result", "note")) == [
        (1, 1, result, previous.effectiveness_note)
    ]


@pytest.mark.django_db(transaction=True)
def test_migration_preserves_open_closed_failed_and_unchecked_capas(records_supervisor):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    closer = User.objects.create_user(
        "second-records-reviewer", "second-records-reviewer@example.invalid"
    )
    try:
        state = MigrationExecutor(connection).migrate(RECORDS_PREVIOUS)
        previous = state.apps.get_model("nonconformance", "Capa")
        at = timezone.now()
        expected = []
        for status, result in [
            ("closed", "effective"),
            ("effectiveness_check", "effective"),
            ("effectiveness_check", "not_effective"),
            ("open", ""),
        ]:
            values = records_capa_fields(records_supervisor)
            if status == "closed":
                values.update(closed_at=at, closed_by_id=closer.pk, closure_note="Signed off.")
            if result:
                values.update(
                    approved_revision=3,
                    effectiveness=result,
                    effectiveness_note=f"Sample review: {result}",
                    effectiveness_checked_by_id=records_supervisor.pk,
                    effectiveness_checked_at=at,
                )
            record = previous.objects.create(status=status, **values)
            if result:
                expected.append(
                    (
                        record.pk,
                        1,
                        3,
                        "",
                        None,
                        result,
                        values["effectiveness_note"],
                        records_supervisor.pk,
                        at,
                    )
                )
    finally:
        MigrationExecutor(connection).migrate(leaves)
    assert (
        list(
            CapaCheck.objects.order_by("capa_id").values_list(
                "capa_id",
                "number",
                "plan_revision",
                "planned",
                "planned_from",
                "result",
                "note",
                "checked_by_id",
                "checked_at",
            )
        )
        == expected
    )


@pytest.mark.parametrize("distinct_field", ["plan_revision", "planned"])
@pytest.mark.django_db(transaction=True)
def test_reverse_preserves_check_one_with_snapshot_only_on_the_row(
    records_supervisor, distinct_field
):
    checked_at = timezone.now()
    record = Capa.objects.create(
        **records_capa_fields(records_supervisor),
        approved_revision=2,
        status="effectiveness_check",
        effectiveness="effective",
        effectiveness_note="Read the courier sign-out sheets.",
        effectiveness_checked_at=checked_at,
        effectiveness_checked_by=records_supervisor,
    )
    row_values = {
        "plan_revision": 2,
        "planned": "",
        "planned_from": None,
    }
    if distinct_field == "plan_revision":
        row_values["plan_revision"] = 1
    else:
        row_values.update(
            planned="Count the completed sign-out sheets.", planned_from=timezone.localdate()
        )
    # Valid stored rows differing from the backfill solely in their revision or snapshot.
    row = CapaCheck.objects.create(
        capa=record,
        number=1,
        result=record.effectiveness,
        note=record.effectiveness_note,
        checked_at=checked_at,
        checked_by=records_supervisor,
        **row_values,
    )
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with pytest.raises(DatabaseError, match="0008 cannot be reversed"):
            MigrationExecutor(connection).migrate(RECORDS_PREVIOUS)
        assert CapaCheck.objects.filter(pk=row.pk, **row_values).exists()
    finally:
        MigrationExecutor(connection).migrate(leaves)


@pytest.mark.django_db(transaction=True)
def test_reverse_waits_for_a_check_plan_being_saved(records_supervisor):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    worker_pid = Future()

    def reverse_migration():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid = cursor.fetchone()[0]

            def rendered(event, *args):
                # Measure lock contention independently of the historical registry build.
                if event == "render_success":
                    worker_pid.set_result(pid)

            MigrationExecutor(connection, progress_callback=rendered).migrate(RECORDS_PREVIOUS)
        except Exception as exc:
            if not worker_pid.done():
                worker_pid.set_exception(exc)
            raise
        finally:
            connection.close()

    try:
        # Later reversals also lock the CAPA table. Race only 0008's own check.
        state = MigrationExecutor(connection).migrate(
            [("nonconformance", "0008_capa_planned_check")]
        )
        records = state.apps.get_model("nonconformance", "Capa").objects
        record = records.create(**records_capa_fields(records_supervisor))
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                record.check_plan = "Read the new handover sheets."
                record.check_from = timezone.localdate()
                record.revision += 1
                record.save()
                reversing = executor.submit(reverse_migration)
                pid = worker_pid.result(timeout=120)
                with connection.cursor() as cursor:
                    deadline = monotonic() + 15
                    while True:
                        cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                        if cursor.fetchone()[0]:
                            break
                        if reversing.done():
                            reversing.result()
                            pytest.fail("Reversal finished before the plan committed.")
                        assert monotonic() < deadline, (
                            "Reversal never waited for the planning transaction."
                        )
                        sleep(0.025)
            with pytest.raises(DatabaseError, match="0008 cannot be reversed"):
                reversing.result(timeout=15)
    finally:
        MigrationExecutor(connection).migrate(leaves)
    saved = Capa.objects.get(pk=record.pk)
    assert (saved.check_plan, saved.check_from) == (record.check_plan, record.check_from)


@pytest.mark.django_db
def test_check_constraints_on_the_stored_plan_and_each_row(records_supervisor):
    record = Capa.objects.create(**records_capa_fields(records_supervisor))
    today = timezone.localdate()
    for what, day in [("Check sheet", None), ("", today), ("\u2003", today)]:
        with (
            pytest.raises(IntegrityError, match="capa_check_planned_complete"),
            transaction.atomic(),
        ):
            Capa.objects.filter(pk=record.pk).update(check_plan=what, check_from=day)
    valid = {
        "capa": record,
        "number": 1,
        "plan_revision": 1,
        "planned": "",
        "planned_from": None,
        "result": "effective",
        "note": "All sheets had the new label.",
        "checked_by": records_supervisor,
        "checked_at": timezone.now(),
    }
    for constraint, changes in [
        ("capa_check_number", {"number": 0}),
        ("capa_check_note", {"note": "\u2003"}),
        ("capa_check_result", {"result": "pending"}),
        ("capa_check_row_planned_complete", {"planned": "Read sheets"}),
        ("capa_check_row_planned_complete", {"planned_from": today}),
        ("capa_check_row_planned_complete", {"planned": "\u2003", "planned_from": today}),
    ]:
        with pytest.raises(IntegrityError, match=constraint), transaction.atomic():
            CapaCheck.objects.create(**{**valid, **changes})
    assert not record.checks.exists()


@pytest.mark.django_db(transaction=True, reset_sequences=True)
def test_seed_twice_and_reset_restore_the_two_plans_and_clear_recorded_checks(
    monkeypatch, settings
):
    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    monkeypatch.setenv("DEMO_PASSWORD", get_random_string(32))
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

    def plans():
        return list(
            Capa.objects.order_by("number").values_list(
                "number", "check_plan", "check_from", "approved_revision"
            )
        )

    def signed_plan():
        [approval] = capa_selectors.approvals(Capa.objects.get(number="CAPA-000001"))
        assert approval.intact
        return approval.signed["record"]["effectiveness_check"]

    call_command("seed_demo", stdout=StringIO())
    original = plans()
    # The last two are the closed CAPA and the one awaiting approval of a revision.
    assert [row[0] for row in original] == [
        "CAPA-000001",
        "CAPA-000002",
        "CAPA-000003",
        "CAPA-000004",
    ]
    assert all(row[1] and row[2] for row in original)
    assert [row[3] for row in original] == [1, 0, 1, 1]
    assert signed_plan() == {"what": original[0][1], "from": original[0][2].isoformat()}
    event_count = AuditEvent.objects.count()
    call_command("seed_demo", stdout=StringIO())
    assert plans() == original and AuditEvent.objects.count() == event_count
    courier = Capa.objects.get(number="CAPA-000001")
    CapaCheck.objects.create(
        capa=courier,
        number=1,
        plan_revision=1,
        planned=courier.check_plan,
        planned_from=courier.check_from,
        result="effective",
        note="Reset smoke check.",
        checked_by=courier.owner,
        checked_at=timezone.now(),
    )
    call_command("reset_demo", interactive=False, stdout=StringIO())
    # The check recorded after seeding is gone; the seed's own (the closed story CAPA's) is back.
    assert not CapaCheck.objects.filter(capa__number="CAPA-000001").exists()
    assert list(CapaCheck.objects.values_list("capa__number", "note")) == [
        (
            "CAPA-000003",
            "Compared 412 reception labels with their requests: no collection time differed.",
        )
    ]
    assert plans() == original
    assert signed_plan() == {"what": original[0][1], "from": original[0][2].isoformat()}


def test_closing_completeness_refuses_duplicate_earlier_check_numbers(ctx):
    """Check the reader's consistency rule on a copy of genuine facts held only in memory."""
    workflow.to_checked(ctx)
    workflow.check(ctx, note="The evening shift also reconciled.")
    workflow.check(ctx, note="The morning and evening totals agreed.")
    workflow.close(ctx)
    [closing] = capa_selectors.closings(workflow.cur(ctx))
    assert closing.intact
    facts = closing.signed
    assert [item["number"] for item in facts["earlier_checks"]] == [1, 2]
    facts["earlier_checks"][1]["number"] = 1
    assert not signing._complete(facts, "capa")


def test_plan_help_explains_what_history_shows_for_a_text_only_change(client, ctx, settings):
    workflow.to_implementing(ctx)
    client.force_login(ctx.agent)
    day = workflow.cur(ctx).check_from
    reason = "Include the late dispatches."
    form_save(
        client,
        ctx,
        "check-plan",
        check_plan="Compare both dispatch shifts.",
        check_from=day,
        reason=reason,
    )
    latest = client.get(form_address(ctx, "detail")).context["history"][-1]
    assert latest["title"] == "Effectiveness check planned" and latest["reason"] == reason
    help_path = settings.BASE_DIR / "docs/pages/nonconformance/capa-check-plan.json"
    guide = json.loads(help_path.read_text())
    description = next(
        item["description"]
        for section in guide["sections"]
        for item in section.get("items", [])
        if item["label"] == "Save planned check"
    )
    if "with Check from before and after, and the reason when given" in description:
        assert ("Check from", day.isoformat(), day.isoformat()) in latest["changes"], description
