"""Old and current settings forms, refused posts and genuine session-limit copies."""

from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse

from nonconformance import capa_services, capa_views
from nonconformance.capa_forms import SettingsForm
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import set_days
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db
STALE = "The CAPA lists changed after you opened this page. Reload it and review them."


class PreviousSettingsForm(SettingsForm):
    """The previous release had just the two editable lists and their revision."""

    recurrence_watch_days = None


def open_previous(client, url):
    with patch.object(capa_views, "SettingsForm", PreviousSettingsForm):
        page = client.get(url)
    assert "recurrence_watch_days" not in PostedControls(page).values
    return page


@pytest.mark.parametrize("changed", [False, True], ids=["same-revision", "other-supervisor-saved"])
@pytest.mark.parametrize("stage", ["previous-form", "after-refusal"])
def test_kept_typing_from_an_older_form_keeps_the_period_and_its_revision(
    client, ctx, changed, stage
):
    url = reverse("nonconformance:capa-settings")
    set_days(ctx, 30)
    client.force_login(ctx.lead)
    page = open_previous(client, url)
    if stage == "after-refusal":
        bad = {**PostedControls(page).values, "risk_levels": "Routine\nROUTINE"}
        page = client.post(url, bad)
        assert "Each risk level is listed once" in page.text
    original = keep_page(
        client,
        ctx.lead,
        page,
        {"risk_levels": "Routine\nHigh", "reason": "Adopt the new risk levels."},
    )
    if changed:
        colleague = Client()
        colleague.force_login(ctx.lead2)
        other = PostedControls(colleague.get(url)).values
        assert (
            colleague.post(
                url, {**other, "recurrence_watch_days": "60", "reason": "Extend monitoring."}
            ).status_code
            == 302
        )
    restored = PostedControls(client.get(url)).values
    assert restored["expected_revision"] == original["expected_revision"]
    expected_period = "60" if changed and stage == "previous-form" else "30"
    assert restored["recurrence_watch_days"] == expected_period
    assert restored["risk_levels"] == "Routine\nHigh"
    reply = client.post(url, restored)
    current = capa_services.current_settings()
    if changed:
        assert reply.status_code == 200 and STALE in reply.text
        assert current.recurrence_watch_days == 60 and current.risk_levels == []
    else:
        assert reply.status_code == 302
        assert current.recurrence_watch_days == 30 and current.risk_levels == ["Routine", "High"]


@pytest.mark.parametrize(
    "older", [False, True], ids=["current-invalid-period", "previous-invalid-list"]
)
def test_invalid_stale_form_explains_both_refusals(client, ctx, older):
    url = reverse("nonconformance:capa-settings")
    set_days(ctx, 12)
    client.force_login(ctx.lead)
    data = PostedControls(open_previous(client, url) if older else client.get(url)).values
    colleague = Client()
    colleague.force_login(ctx.lead2)
    winner = PostedControls(colleague.get(url)).values
    assert (
        colleague.post(
            url, {**winner, "recurrence_watch_days": "25", "reason": "Extend monitoring."}
        ).status_code
        == 302
    )
    name, invalid = ("risk_levels", "R" * 4001) if older else ("recurrence_watch_days", "731")
    refused = client.post(url, {**data, name: invalid})
    assert refused.status_code == 200 and name in refused.context["form"].errors
    drawn = PostedControls(refused).values
    assert drawn[name] == invalid and drawn["expected_revision"] == data["expected_revision"]
    assert capa_services.current_settings().recurrence_watch_days == 25
    assert STALE in refused.context["form"].non_field_errors(), (
        "The field error hides the stale revision"
    )


@pytest.mark.parametrize("days", ["", "1", "730"])
def test_retry_preserves_an_explicit_period_even_after_a_session_limit(client, ctx, days):
    url = reverse("nonconformance:capa-settings")
    set_days(ctx, 20)
    client.force_login(ctx.lead)
    data = PostedControls(client.get(url)).values
    page = client.post(url, {**data, "risk_levels": "Low\nLow", "recurrence_watch_days": days})
    assert PostedControls(page).values["recurrence_watch_days"] == days
    keep_page(
        client, ctx.lead, page, {"risk_levels": "Low\nHigh", "reason": "Revise the risk levels."}
    )
    restored = PostedControls(client.get(url)).values
    assert restored["recurrence_watch_days"] == days
    assert client.post(url, restored).status_code == 302
    assert capa_services.current_settings().recurrence_watch_days == (int(days) if days else None)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "commit", [False, True], ids=["other-save-rolls-back", "other-save-commits"]
)
def test_missing_period_and_revision_survive_the_wait_for_another_save(ctx, commit):
    from concurrent.futures import ThreadPoolExecutor

    from django.db import transaction

    from nonconformance.tests.test_review_recurrence_round1_concurrency import (
        submit,
        wait_for_watch_lock,
    )

    url = reverse("nonconformance:capa-settings")
    set_days(ctx, 12)
    older, colleague = Client(), Client()
    older.force_login(ctx.lead)
    colleague.force_login(ctx.lead2)
    old_values = PostedControls(open_previous(older, url)).values
    other_values = PostedControls(colleague.get(url)).values
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            saved = colleague.post(
                url, {**other_values, "recurrence_watch_days": "40", "reason": "Extend monitoring."}
            )
            assert saved.status_code == 302
            pid, posting = submit(
                pool,
                lambda: older.post(
                    url, {**old_values, "risk_levels": "New list", "reason": "Revise risk levels."}
                ),
            )
            wait_for_watch_lock(pid, posting, "ExclusiveLock")
            transaction.set_rollback(not commit)
        result = posting.result(timeout=20)
    current = capa_services.current_settings()
    if commit:
        assert result.status_code == 200 and STALE in result.text
        assert (current.recurrence_watch_days, current.risk_levels) == (40, [])
    else:
        assert result.status_code == 302
        assert (current.recurrence_watch_days, current.risk_levels) == (12, ["New list"])
