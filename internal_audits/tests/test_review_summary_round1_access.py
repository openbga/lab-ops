"""Ordinary requests to the audit summary, including the first request after a module switch."""

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.handlers.base import BaseHandler
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import AUDIT_CAPABILITY, has_capability
from core import modules
from core.models import LabModule
from nonconformance.tests.test_review_round1 import in_second_connection

pytestmark = pytest.mark.django_db
SUMMARY = reverse("internal_audits:summary")

# Status for GET/HEAD and then POST, for an otherwise valid request.
AUDIENCES = [
    ("anonymous", 302, 302),
    ("inactive", 302, 302),
    ("portal", 403, 405),
    ("no_role", 403, 405),
    ("tech", 200, 405),
    ("agent", 200, 405),
    ("manager", 200, 405),
    ("sup", 200, 405),
    ("admin", 200, 405),
    ("aud", 200, 405),
    ("ended", 200, 405),
]


def sign_in(client, request, audience):
    if audience == "anonymous":
        return
    fixture_name = {"inactive": "tech", "ended": "aud"}.get(audience, audience)
    user = request.getfixturevalue(fixture_name)
    client.force_login(user)
    if audience == "inactive":
        user.is_active = False
        user.save(update_fields=["is_active"])
    if audience == "ended":
        CapabilityEnd.objects.create(
            user=user,
            permission=user.user_permissions.get(codename=AUDIT_CAPABILITY),
            ends_at=timezone.now() - timedelta(days=1),
        )
    if audience in ("aud", "ended"):
        assert has_capability(user, AUDIT_CAPABILITY) == (audience == "aud")


@pytest.mark.parametrize(("audience", "read_status", "post_status"), AUDIENCES)
def test_method_and_cache_contract(client, modules_on, request, audience, read_status, post_status):
    sign_in(client, request, audience)
    for method, status in [("get", read_status), ("head", read_status), ("post", post_status)]:
        response = getattr(client, method)(SUMMARY)
        assert response.status_code == status, method
        directives = set(response.headers["Cache-Control"].split(", "))
        assert {"no-store", "private", "no-cache", "max-age=0"} <= directives
        if method == "head":
            assert response.content == b""
        if status == 302:
            location = urlsplit(response.url)
            assert location.path == reverse("account_login")
            assert parse_qs(location.query)["next"] == [SUMMARY]
        if status == 405:
            assert set(response.headers["Allow"].split(", ")) == {"GET", "HEAD"}
        if method == "get" and status == 200:
            assert response.context["page_title"] == "Audit summary"


@pytest.mark.parametrize("audience", [case[0] for case in AUDIENCES])
def test_module_already_off_matches_an_unknown_address(
    client, settings, modules_on, request, audience
):
    settings.DEBUG = False
    sign_in(client, request, audience)
    LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
    for method in ("get", "head", "post"):
        route = getattr(client, method)
        off, missing = route(SUMMARY), route("/unlisted-review-page/")
        assert off.status_code == missing.status_code == 404
        assert off.headers.get("Cache-Control") == missing.headers.get("Cache-Control")
        assert b"months-heading" not in off.content


def test_post_with_csrf_enforced(modules_on, tech):
    browser = Client(enforce_csrf_checks=True)
    browser.force_login(tech)
    on = browser.post(SUMMARY)
    assert on.status_code == 403
    assert "no-store" in on.headers["Cache-Control"]
    LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
    assert browser.post(SUMMARY).status_code == 404


@pytest.mark.django_db(transaction=True)
def test_switch_off_after_resolve_matches_route_contract(
    client, settings, modules_on, admin, monkeypatch
):
    """A switch saved after the request read the switches takes effect from the next request.

    Adapted after round 1 (finding 4): the URL helper now says the module is checked in the
    request's one reading of the switches (core.modules.ModuleAddressMiddleware), so the request
    already resolved answers as the module was when it was read (an anonymous reader is sent to
    sign in), and the next request is Not found."""
    settings.DEBUG = False
    resolve = BaseHandler.resolve_request
    switched = []

    def resolve_then_switch(handler, request):
        match = resolve(handler, request)
        if match.view_name == "internal_audits:summary" and not switched:
            switched.append(
                in_second_connection(
                    lambda: modules.set_enabled(
                        actor=admin,
                        key="internal_audits",
                        enabled=False,
                        expected_revision=1,
                        reason="Finish the synthetic review.",
                    )
                )
            )
        return match

    monkeypatch.setattr(BaseHandler, "resolve_request", resolve_then_switch)
    # Anonymous HEAD keeps this routing check independent of account and record access.
    resolved = client.head(SUMMARY)
    next_request = client.head(SUMMARY)
    assert switched == [True]
    assert resolved.status_code == 302 and "login" in resolved["Location"]
    assert next_request.status_code == 404
    assert resolved.content == next_request.content == b""
