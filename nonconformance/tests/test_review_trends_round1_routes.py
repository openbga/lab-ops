"""The new addresses, including their responses when an account or the module changes."""

import logging
from urllib.parse import urlsplit

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from jobs.actor import system_account
from nonconformance import capa_services, services, trends
from nonconformance.models import Capa, Trend, TrendRule
from nonconformance.tests.test_review_kept_typing_nonconformance import keep_page

pytestmark = pytest.mark.django_db

ROUTES = {
    "trend-list": None,
    "trend-rules": None,
    "trend-detail": "trend",
    "capa-detail": "capa",
    "trend-rule-create": None,
    "trend-rule-edit": "rule",
    "trend-rule-retire": "rule",
    "trend-capa": "trend",
    "trend-decision": "trend",
}
FORMS = (
    "trend-rule-create",
    "trend-rule-edit",
    "trend-rule-retire",
    "trend-capa",
    "trend-decision",
)
READERS = ("technical", "account_manager", "client_services")
KEEPERS = ("supervisor", "admin")
SIGNED_OUT = ("anonymous", "inactive", "jobs")
AUDIENCES = (*KEEPERS, *READERS, *SIGNED_OUT, "portal", "roleless")


def new_rule(author, name):
    rule, (trend,) = trends.create_rule(
        actor=author, name=name, sources=[], grouping="all", period_days=30, threshold=2
    )
    return rule, trend


@pytest.fixture
def records(module_on, lead2):
    # The creator is always someone other than the person reading or saving.
    for number in (1, 2):
        services.raise_nonconformance(
            actor=lead2,
            title=f"Review sample {number}",
            description="Synthetic review text.",
            source="internal",
            severity="minor",
        )
    rule, trend = new_rule(lead2, "Receipt checks")
    capa = capa_services.raise_capa(
        actor=lead2, title="Review receiving", problem="Repeated receipt issues.", origin="trend"
    )
    return {"rule": rule, "trend": trend, "capa": capa}


def url(name, records, *, missing=False):
    kind = ROUTES[name]
    args = [] if kind is None else [records[kind].pk + (1000000 if missing else 0)]
    return reverse(f"nonconformance:{name}", args=args)


def post_data(name, records):
    reason = "The laboratory revised its receiving procedure."
    return {
        "trend-rule-create": {
            "name": "Sampling checks",
            "sources": ["audit"],
            "grouping": "all",
            "period_days": 10,
            "threshold": 3,
        },
        "trend-rule-edit": {
            "expected_revision": records["rule"].revision,
            "name": "Receipt checks revised",
            "period_days": 7,
            "threshold": 3,
            "reason": reason,
        },
        "trend-rule-retire": {"expected_revision": records["rule"].revision, "reason": reason},
        "trend-capa": {
            "reason": "Address the recurring problem.",
            "expected_revision": records["trend"].revision,
            "title": "Receiving training",
            "problem": "Review receipt training.",
        },
        "trend-decision": {
            "expected_revision": records["trend"].revision,
            "decision": "no_capa",
            "note": "Both cases were corrected independently.",
        },
    }.get(name, {})


def sign_in(client, audience, make_user, portal):
    if audience == "anonymous":
        return
    if audience == "jobs":
        user = system_account()
    elif audience == "inactive":
        user = make_user("former_keeper", "supervisor", is_active=False)
    elif audience == "roleless":
        user = make_user("without_a_role")
    elif audience == "portal":
        user = portal
    else:
        user = make_user("reviewer", audience)
    client.force_login(user)


def state():
    return (
        list(TrendRule.objects.order_by("pk").values_list("pk", "revision", "retired_at")),
        list(Trend.objects.order_by("pk").values_list("pk", "revision", "decision", "capa_id")),
        list(Capa.objects.order_by("pk").values_list("pk", "revision")),
    )


def expected_status(audience, name, method):
    if audience in SIGNED_OUT:
        return 302
    if audience not in (*KEEPERS, *READERS) or (name in FORMS and audience not in KEEPERS):
        return 403
    return 302 if name in FORMS and method == "post" else 200


@pytest.mark.parametrize("audience", AUDIENCES)
@pytest.mark.parametrize("name", ROUTES)
def test_addresses_by_method_and_audience(client, records, make_user, portal, name, audience):
    sign_in(client, audience, make_user, portal)
    before = state()
    address = url(name, records)
    for method in ("get", "head", "post"):
        data = post_data(name, records) if method == "post" else {}
        response = getattr(client, method)(address, data)
        assert response.status_code == expected_status(audience, name, method), method
        assert "no-store" in response.headers.get("Cache-Control", ""), method
        if method == "head":
            assert response.content == b""
        if audience in SIGNED_OUT:
            assert urlsplit(response.url).path == reverse("account_login")
        if name in FORMS and audience in KEEPERS and method == "post":
            assert state() != before
        else:
            assert state() == before


@pytest.mark.parametrize("audience", AUDIENCES)
def test_missing_ids_and_disabled_module(client, records, make_user, portal, module_on, audience):
    sign_in(client, audience, make_user, portal)
    before = state()
    for enabled in (True, False):
        if not enabled:
            module_on.is_enabled = False
            module_on.save(update_fields=["is_enabled"])
        for name, kind in ROUTES.items():
            if enabled and kind is None:
                continue
            address = url(name, records, missing=enabled)
            for method in ("get", "head", "post"):
                reply = getattr(client, method)(
                    address, post_data(name, records) if method == "post" else {}
                )
                if not enabled:
                    expected = 404
                elif audience in SIGNED_OUT:
                    expected = 302
                elif audience in ("roleless", "portal"):
                    expected = 403
                else:
                    expected = 404
                assert reply.status_code == expected, (name, method, enabled)
                # A disabled module returns the site's ordinary unknown-address page; with
                # the switch on, even an anonymous missing-record response must not be stored.
                if enabled or audience not in SIGNED_OUT:
                    assert "no-store" in reply.headers.get("Cache-Control", ""), (name, method)
    assert state() == before


@pytest.mark.parametrize("name", FORMS)
@pytest.mark.parametrize("change", ["demoted", "inactive", "module_off"])
def test_form_saved_after_access_changed(client, records, lead, admin, name, change):
    client.force_login(lead)
    address = url(name, records)
    page = client.get(address)
    assert page.status_code == 200
    data = post_data(name, records)
    if "expected_revision" in data:
        data["expected_revision"] = page.context["form"]["expected_revision"].value()
    before = state()
    if change == "module_off":
        administrator = Client()
        administrator.force_login(admin)
        switch = reverse("lab-module", args=["nonconformance"])
        form = administrator.get(switch).context["form"]
        switched = administrator.post(
            switch,
            {
                "enabled": form["enabled"].value(),
                "expected_revision": form["expected_revision"].value(),
                "reason": "Reviewing the laboratory policy.",
            },
        )
        assert switched.status_code == 302
        expected = 404
    elif change == "inactive":
        lead.is_active = False
        lead.save(update_fields=["is_active"])
        expected = 302
    else:
        technical, _ = Group.objects.get_or_create(name="technical")
        lead.groups.set([technical])
        expected = 403
    saved = client.post(address, data)
    assert saved.status_code == expected
    assert "no-store" in saved.headers.get("Cache-Control", "")
    if change == "inactive":
        assert urlsplit(saved.url).path == reverse("account_login")
    assert state() == before


def test_number_in_address_selects_the_intended_records(client, records, lead, lead2):
    rule, trend = new_rule(lead2, "Second rule")
    second_capa = capa_services.raise_capa(
        actor=lead2, title="Second CAPA", problem="Synthetic issue.", origin="trend"
    )
    other = {"rule": rule, "trend": trend, "capa": second_capa}
    client.force_login(lead)
    for rows in (records, other):
        assert client.get(url("trend-detail", rows)).context["trend"].pk == rows["trend"].pk
        assert client.get(url("capa-detail", rows)).context["capa"].pk == rows["capa"].pk
        assert client.get(url("trend-rule-edit", rows)).context["rule"].pk == rows["rule"].pk
    reply = client.post(
        url("trend-decision", other),
        {
            "note": "The plan covers this case.",
            "expected_revision": trend.revision,
            "decision": "link",
            "number": second_capa.number,
        },
    )
    assert reply.status_code == 302
    trend.refresh_from_db()
    assert trend.capa_id == second_capa.pk
    first = records["trend"]
    first.refresh_from_db()
    assert first.is_waiting
    assert records["capa"].number not in client.get(url("trend-detail", other)).content.decode()


def test_new_rule_draft_restores_multiple_sources(client, module_on, lead):
    client.force_login(lead)
    address = reverse("nonconformance:trend-rule-create")
    typed = {
        "name": "Receiving audit and complaint follow-up",
        "sources": ["audit", "complaint"],
        "grouping": "area_source",
        "period_days": "14",
        "threshold": "4",
    }
    keep_page(client, lead, client.get(address), typed)
    restored = client.get(address)
    assert restored.status_code == 200
    assert "no-store" in restored.headers["Cache-Control"]
    form = restored.context["form"]
    assert set(form["sources"].value()) == set(typed["sources"])
    for field in ("name", "grouping", "period_days", "threshold"):
        assert str(form[field].value()) == typed[field]
    assert not TrendRule.objects.exists()


@pytest.mark.parametrize("name", FORMS)
def test_form_values_stay_out_of_request_log_and_redirect(client, records, lead, caplog, name):
    client.force_login(lead)
    address = url(name, records)
    data = post_data(name, records)
    text = "Synthetic receiving worksheet detail"
    field = {
        "trend-rule-create": "name",
        "trend-rule-edit": "reason",
        "trend-rule-retire": "reason",
        "trend-capa": "problem",
        "trend-decision": "note",
    }[name]
    data[field] = text
    with caplog.at_level(logging.INFO, logger="lab_ops.request"):
        submitted = client.post(address, data)
    assert submitted.status_code == 302
    assert submitted.url in {
        reverse("nonconformance:trend-rules"),
        url("trend-detail", records),
        reverse("nonconformance:capa-detail", args=[Capa.objects.latest("pk").pk]),
    }
    log_entries = [
        entry.getMessage() for entry in caplog.records if entry.name == "lab_ops.request"
    ]
    assert len(log_entries) == 1
    assert "method=POST route=quality/trends/" in log_entries[0]
    assert text not in caplog.text
