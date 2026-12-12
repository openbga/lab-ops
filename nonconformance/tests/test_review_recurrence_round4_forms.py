"""Settings refusals and operator instructions at the edges of the round 3 fixes."""

import pytest
from django.test import Client
from django.urls import reverse

from nonconformance import capa_services
from nonconformance.models import Capa
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import (
    close,
    events_of,
    fresh,
    link,
    marks_of,
    raise_nc,
    reopen,
    set_days,
    watched,
)
from nonconformance.tests.test_recurrence_round1_fixes import plain
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("token_location", ["header", "field"])
def test_post_without_settings_fields_returns_a_validation_response(ctx, token_location):
    client = Client(enforce_csrf_checks=True, raise_request_exception=False)
    client.force_login(ctx.lead)
    address = reverse("nonconformance:capa-settings")
    set_days(ctx, 30)
    revision = capa_services.current_settings().revision
    changes = events_of("capa.settings_changed").count()
    token = PostedControls(client.get(address)).values["csrfmiddlewaretoken"]
    if token_location == "header":
        response = client.post(address, {}, headers={"X-CSRFToken": token})
    else:
        response = client.post(address, {"csrfmiddlewaretoken": token})
    settings = capa_services.current_settings()
    assert (settings.revision, settings.recurrence_watch_days) == (revision, 30)
    assert events_of("capa.settings_changed").count() == changes
    reason = response.exc_info[1] if response.exc_info else None
    assert response.status_code == 200, f"CAPA lists returned {response.status_code}: {reason}"
    assert "expected_revision" in response.context["form"].errors


@pytest.mark.parametrize("other_save", [False, True], ids=["unchanged", "other-supervisor-saved"])
def test_refused_current_form_reports_only_the_applicable_errors(client, ctx, other_save):
    url = reverse("nonconformance:capa-settings")
    client.force_login(ctx.lead)
    set_days(ctx, 90)
    data = PostedControls(client.get(url)).values
    if other_save:
        colleague = Client()
        colleague.force_login(ctx.lead2)
        change = PostedControls(colleague.get(url)).values
        assert (
            colleague.post(
                url, {**change, "recurrence_watch_days": "1", "reason": "Apply the shorter watch."}
            ).status_code
            == 302
        )
    response = client.post(url, {**data, "risk_levels": "Bench A", "recurrence_watch_days": "0"})
    form = response.context["form"]
    assert "recurrence_watch_days" in form.errors and not form.errors.get("expected_revision")
    assert list(form.non_field_errors()).count(capa_services.SETTINGS_STALE) == int(other_save)
    posted = PostedControls(response).values
    assert (posted["risk_levels"], posted["expected_revision"]) == (
        "Bench A",
        data["expected_revision"],
    )
    assert capa_services.current_settings().recurrence_watch_days == (1 if other_save else 90)


@pytest.mark.parametrize("previously_approved", [False, True], ids=["first-plan", "revised-plan"])
def test_decision_help_explains_when_the_reopened_plan_can_change(client, ctx, previously_approved):
    if previously_approved:
        watched(ctx)
    else:
        # Supported carried-forward CAPA with no earlier plan approval.
        Capa.objects.filter(pk=ctx.capa.pk).update(status="effectiveness_check")
        set_days(ctx, 10)
        link(ctx, raise_nc(ctx.lead))
        capa.check(ctx)
        close(ctx)
    [mark] = marks_of(raise_nc(ctx.tech))
    client.force_login(ctx.lead)
    address = reverse("nonconformance:recurrence-decision", args=[mark.pk])
    response = client.get(address)
    task = next(
        item
        for item in response.context["page_documentation"]["tasks"]
        if item["title"] == "Act on a recurrence"
    )
    instructions = " ".join(task["steps"]).casefold()
    reopened = reopen(ctx)
    destination = "implementing" if previously_approved else "investigating"
    assert reopened.status == destination
    screen = plain(client.get(address))
    assert "can change its plan" in screen
    action = capa.add(ctx, description="Check the affected receiving labels.")
    assert action.capa_id == reopened.pk and fresh(reopened).status == destination
    if not previously_approved:
        assert (
            "once it is in implementing" not in instructions or "investigating" in instructions
        ), instructions
