"""HTTP regression checks for the recurrence workflow. All people and records are synthetic."""

import logging
from urllib.parse import urlsplit

import pytest
from django.test import Client
from django.urls import reverse

from accounts import confirmation
from core.models import LabModule
from jobs.actor import system_account
from jobs.models import Notice
from nonconformance import capa_services, recurrence
from nonconformance.models import CapaClosing
from nonconformance.tests.conftest import PASSWORD
from nonconformance.tests.test_capa_services import ctx, helper  # noqa: F401
from nonconformance.tests.test_recurrence import (
    AREA,
    cur,
    fresh,
    hidden,
    marks_of,
    other_world,
    prepare,
    raise_nc,
    watched,
)
from nonconformance.tests.test_review_kept_typing_nonconformance import keep_page

pytestmark = pytest.mark.django_db

SIGNED_OUT = ("anonymous", "inactive", "jobs")
NON_STAFF = ("roleless", "portal")
SUPERVISORS = ("supervisor", "admin")
AUDIENCES = (
    *SIGNED_OUT,
    *NON_STAFF,
    "client_services",
    "technical",
    "account_manager",
    "owner",
    *SUPERVISORS,
)
METHODS = ("get", "head", "post")
NOTE = "Synthetic review: a second receipt used the superseded label."


@pytest.fixture
def case(ctx):  # noqa: F811
    watched(ctx)
    ctx.record = raise_nc(ctx.tech)
    (ctx.mark,) = marks_of(ctx.record)
    ctx.ready = other_world(ctx, title="Separate CAPA ready to sign")
    prepare(ctx.ready, (AREA, "audit"))
    Notice.objects.filter(topic=recurrence.TOPIC, object_id=ctx.mark.pk).update(
        status="failed", attempts=3
    )
    return ctx


def address(name, case, *, missing=False):
    if name == "overview":
        return reverse("jobs:overview")
    records = {
        "recurrence-decision": case.mark,
        "capa-detail": case.capa,
        "detail": case.record,
        "capa-close": case.ready.capa,
    }
    args = [10**9 if missing else records[name].pk] if name in records else []
    return reverse(f"nonconformance:{name}", args=args)


READ_PAGES = ("recurrence-list", "capa-detail", "detail", "overview")
FORMS = ("recurrence-decision", "capa-close", "capa-settings")


def login(client, case, audience, make_user):
    if audience == "anonymous":
        return None
    actors = {
        "roleless": case.no_role,
        "portal": case.portal,
        "owner": case.agent,
        "supervisor": case.lead2,
        "technical": case.tech,
        "admin": case.admin,
    }
    if audience == "jobs":
        actor = system_account()
    elif audience == "inactive":
        actor = make_user("former-lead", "supervisor", is_active=False)
    elif audience in actors:
        actor = actors[audience]
    else:
        actor = make_user("reader", audience)
    client.force_login(actor)
    return actor


def expected(name, audience, method):
    if audience in SIGNED_OUT:
        return 302
    if audience in NON_STAFF:
        return 403
    if name == "overview" and audience != "admin":
        return 403
    if name == "recurrence-decision" and audience not in (*SUPERVISORS, "owner"):
        return 403
    if name == "capa-close" and audience not in SUPERVISORS:
        return 403
    if name == "capa-settings" and method == "post" and audience not in SUPERVISORS:
        return 403
    return 302 if method == "post" and name in FORMS else 200


def post_data(name, case, opened):
    if name == "recurrence-decision":
        return {"decision": "recurrence", "expected_revision": case.mark.revision, "note": NOTE}
    if name == "capa-settings":
        current = capa_services.current_settings()
        return {
            "reason": "Use the revised risk procedure.",
            "risk_levels": "\n".join(current.risk_levels),
            "root_cause_methods": "\n".join(current.root_cause_methods),
            "recurrence_watch_days": "12",
            "expected_revision": current.revision,
        }
    if name == "capa-close":
        fields = (
            hidden(opened)
            if opened.status_code == 200
            else {"expected_revision": cur(case.ready).revision}
        )
        return {
            **fields,
            "confirm_username": opened.wsgi_request.user.username,
            confirmation.PASSWORD_FIELD: PASSWORD,
            "note": NOTE,
        }
    return {}


@pytest.mark.parametrize("audience", AUDIENCES)
def test_addresses_by_audience_and_method(client, case, audience, make_user):
    actor = login(client, case, audience, make_user)
    for name in (*READ_PAGES, *FORMS):
        url = address(name, case)
        opened = client.get(url)
        for method in METHODS:
            if method == "get":
                response = opened
            elif method == "head":
                response = client.head(url)
                assert response.content == b""
            else:
                response = client.post(url, post_data(name, case, opened))
            assert response.status_code == expected(name, audience, method), (name, method)
            if name != "overview" or audience not in SIGNED_OUT:
                assert "no-store" in response.get("Cache-Control", ""), (name, method)
            if audience in SIGNED_OUT:
                assert urlsplit(response.url).path == reverse("account_login")
        if name == "overview" and audience == "admin":
            assert opened.context["notices"][0]["capa_id"] == case.capa.pk
        if name == "recurrence-decision":
            decision = fresh(case.mark)
            if audience in (*SUPERVISORS, "owner"):
                assert (decision.decided_by_id, decision.decision_note) == (actor.pk, NOTE)
            else:
                assert decision.is_waiting
        if name == "capa-close":
            assert CapaClosing.objects.filter(capa=case.ready.capa).exists() == (
                audience in SUPERVISORS
            )
        if name == "capa-settings":
            assert recurrence.watch_days() == (12 if audience in SUPERVISORS else 30)


@pytest.mark.parametrize("audience", AUDIENCES)
def test_absent_records_and_disabled_module(client, case, audience, make_user):
    login(client, case, audience, make_user)
    for name in ("capa-detail", "detail", "recurrence-decision", "capa-close"):
        missing = address(name, case, missing=True)
        for method in METHODS:
            reply = getattr(client, method)(missing)
            expected_code = 302 if audience in SIGNED_OUT else 403 if audience in NON_STAFF else 404
            assert reply.status_code == expected_code, (name, method)
            assert "no-store" in reply.get("Cache-Control", ""), (name, method)

    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    for name in ("recurrence-list", "capa-detail", "detail", *FORMS):
        for method in METHODS:
            reply = getattr(client, method)(address(name, case))
            assert reply.status_code == 404, (name, method)
            if audience not in SIGNED_OUT:
                assert "no-store" in reply.get("Cache-Control", ""), (name, method)
    for method in METHODS:
        reply = getattr(client, method)(address("overview", case))
        assert reply.status_code == expected("overview", audience, method), method
        if audience == "admin":
            row = reply.context["notices"][0]
            assert (row["capa_id"], row["reference"], row["recipient"]) == (None, "", "")
    assert fresh(case.mark).is_waiting
    assert not cur(case.ready).is_closed


@pytest.mark.parametrize("name", FORMS)
def test_switch_off_after_an_authorized_form_was_drawn(client, case, name):
    client.force_login(case.lead2)
    url = address(name, case)
    opened = client.get(url)
    assert opened.status_code == 200
    data = post_data(name, case, opened)
    admin = Client()
    admin.force_login(case.admin)
    switch = reverse("lab-module", args=["nonconformance"])
    controls = admin.get(switch).context["form"]
    response = admin.post(
        switch,
        {
            "enabled": controls["enabled"].value(),
            "expected_revision": controls["expected_revision"].value(),
            "reason": "Pause the synthetic review.",
        },
    )
    assert response.status_code == 302
    reply = client.post(url, data)
    assert reply.status_code == 404 and "no-store" in reply["Cache-Control"]
    assert fresh(case.mark).is_waiting
    assert not cur(case.ready).is_closed
    assert recurrence.watch_days() == 30


def test_decision_address_selects_only_its_mark_and_keeps_notes_out_of_logs(client, case, caplog):
    another = other_world(case, title="Another recurrence watch", owner=case.tech)
    another.agent, another.tech = case.tech, case.agent
    watched(another, specs=(("Dispatch", "audit"),))
    record = raise_nc(case.lead, area="Dispatch", source="audit")
    (mark,) = marks_of(record)
    url = reverse("nonconformance:recurrence-decision", args=[mark.pk])
    client.force_login(case.agent)
    assert client.get(url).status_code == 403
    assert client.post(url, post_data("recurrence-decision", case, None)).status_code == 403
    client.force_login(case.tech)
    form_page = client.get(url)
    assert form_page.context["nc"].pk == record.pk
    assert form_page.context["capa"].pk == another.capa.pk
    with caplog.at_level(logging.INFO, logger="lab_ops.request"):
        reply = client.post(url, {**hidden(form_page), "decision": "not_recurrence", "note": NOTE})
    assert reply.status_code == 302
    assert reply.url == reverse("nonconformance:capa-detail", args=[another.capa.pk])
    assert fresh(mark).decision_note == NOTE
    assert fresh(case.mark).is_waiting
    assert any("method=POST" in row.getMessage() for row in caplog.records)
    assert NOTE not in caplog.text


def test_session_limited_decision_restores_only_on_its_mark(client, case):
    client.force_login(case.agent)
    path = address("recurrence-decision", case)
    keep_page(client, case.agent, client.get(path), {"note": NOTE, "decision": "not_recurrence"})
    other_record = raise_nc(case.tech)
    (other_mark,) = marks_of(other_record)
    other_url = reverse("nonconformance:recurrence-decision", args=[other_mark.pk])
    assert NOTE not in client.get(other_url).text
    restored = client.get(path)
    assert restored.status_code == 200 and "no-store" in restored["Cache-Control"]
    form = restored.context["form"]
    assert form["note"].value() == NOTE
    assert form["decision"].value() == "not_recurrence"
    assert int(form["expected_revision"].value()) == case.mark.revision
    assert fresh(case.mark).is_waiting and fresh(other_mark).is_waiting
