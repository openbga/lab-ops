"""HTTP form binding and recovery after a request supplies no editable fields."""

import pytest
from django.test import Client
from django.urls import reverse

from nonconformance import capa_services
from nonconformance.models import CapaSettings
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import events_of, fresh, marks_of, raise_nc, watched
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("token_location", ["header", "field"])
def test_a_decision_post_without_answers_shows_the_required_field_errors(ctx, token_location):
    watched(ctx)
    [mark] = marks_of(raise_nc(ctx.tech))
    url = reverse("nonconformance:recurrence-decision", args=[mark.pk])
    browser = Client(enforce_csrf_checks=True)
    browser.force_login(ctx.agent)
    token = PostedControls(browser.get(url)).values["csrfmiddlewaretoken"]
    if token_location == "header":
        response = browser.post(url, {}, headers={"X-CSRFToken": token})
    else:
        response = browser.post(url, {"csrfmiddlewaretoken": token})
    assert response.status_code == 200 and fresh(mark).is_waiting
    assert not events_of("capa.recurrence_decided").exists()
    form = response.context["form"]
    assert {"decision", "note"} <= form.errors.keys(), (
        f"Empty decision POST returned {response.status_code}, bound={form.is_bound}, "
        f"field errors={list(form.errors)}"
    )
    assert "This field is required." in response.text


def test_empty_settings_post_never_creates_defaults_and_reload_picks_up_another_save(ctx):
    supervisor = Client(enforce_csrf_checks=True)
    supervisor.force_login(ctx.lead)
    url = reverse("nonconformance:capa-settings")
    initial = PostedControls(supervisor.get(url)).values
    refused = supervisor.post(url, {}, headers={"X-CSRFToken": initial["csrfmiddlewaretoken"]})
    assert refused.status_code == 200 and "expected_revision" in refused.context["form"].errors
    assert capa_services.SETTINGS_STALE in refused.context["form"].non_field_errors()
    assert not CapaSettings.objects.exists() and not events_of("capa.settings_changed").exists()

    colleague = Client()
    colleague.force_login(ctx.lead2)
    fields = PostedControls(colleague.get(url)).values
    assert colleague.post(url, {**fields, "recurrence_watch_days": "730"}).status_code == 302
    recovered = PostedControls(supervisor.get(url)).values
    assert recovered["recurrence_watch_days"] == "730"
    assert int(recovered["expected_revision"]) == int(initial["expected_revision"]) + 1
    assert (
        supervisor.post(
            url, {**recovered, "risk_levels": "Low", "reason": "Update the risk scale."}
        ).status_code
        == 302
    )
    saved = CapaSettings.objects.get()
    assert (saved.recurrence_watch_days, saved.risk_levels) == (730, ["Low"])
    assert events_of("capa.settings_changed").count() == 2


def test_empty_settings_post_leaves_the_session_copy_for_the_next_get(client, ctx):
    url = reverse("nonconformance:capa-settings")
    client.force_login(ctx.lead)
    old = keep_page(client, ctx.lead, client.get(url), {"risk_levels": "Previously typed"})
    colleague = Client()
    colleague.force_login(ctx.lead2)
    other = PostedControls(colleague.get(url)).values
    assert colleague.post(url, {**other, "recurrence_watch_days": "14"}).status_code == 302

    refused = client.post(url, {})
    assert refused.context["form"].is_bound
    assert PostedControls(refused).values["risk_levels"] == ""
    restored = PostedControls(client.get(url)).values
    assert restored["risk_levels"] == "Previously typed"
    assert restored["expected_revision"] == old["expected_revision"]
    second = client.post(url, restored)
    assert capa_services.SETTINGS_STALE in second.context["form"].non_field_errors()
    saved = CapaSettings.objects.get()
    assert (saved.risk_levels, saved.recurrence_watch_days) == ([], 14)
