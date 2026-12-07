"""A page crossing laboratory midnight uses the same version throughout its reading."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone

from documents import services, views
from documents.forms import ReviewPeriodForm
from documents.models import Review

from .conftest import PASSWORD
from .test_concurrency import in_thread
from .test_review_pages import detail_url, period_url, review_url
from .test_review_reviews_round2_period import (
    EVENING,
    MORNING,
    before_midnight,
    period_events,
    period_payload,
)
from .test_review_reviews_round2_period import replacement as replacement
from .test_reviews import at, fresh
from .test_reviews_round1_resolution import browser, hidden

pytestmark = pytest.mark.django_db


def cross_midnight_while_reading(monkeypatch, before):
    """Advance only the wall clock, after the view acquires its own reading."""
    now = before
    read_account = views.reading_account

    def read(request):
        nonlocal now
        account = read_account(request)
        now = before + timedelta(seconds=4)
        return account

    monkeypatch.setattr(timezone, "now", lambda: now)
    monkeypatch.setattr(views, "reading_account", read)


@pytest.mark.parametrize("method", ["get", "head"])
@pytest.mark.parametrize("route", ["list", "detail", "review-period", "version-review"])
def test_page_keeps_the_version_from_opening_and_next_request_sees_turnover(
    replacement, lead, director, method, route, monkeypatch
):
    document, old, new = replacement
    before = before_midnight()
    with at(before):
        client = browser(lead if route == "review-period" else director)
    addresses = {
        "list": reverse("documents:list"),
        "detail": detail_url(document),
        "review-period": period_url(document),
        "version-review": review_url(document, old),
    }
    url = addresses[route]
    cross_midnight_while_reading(monkeypatch, before)
    opened = getattr(client, method)(url)
    assert opened.status_code == 200
    if method == "head":
        assert opened.content == b""
    assert services.laboratory_today() == MORNING

    if route == "list":
        assert opened.context["today"] == EVENING
        assert next(iter(opened.context["page_obj"])).current_id == old.pk
        next_page = client.get(url)
        assert next_page.context["today"] == MORNING
        assert next(iter(next_page.context["page_obj"])).current_id == new.pk
    elif route == "detail":
        assert opened.context["current"].pk == old.pk
        assert opened.context["document"].next_review == services.add_months(old.effective_from, 1)
        next_page = client.get(url)
        assert next_page.context["current"].pk == new.pk
        assert next_page.context["document"].next_review == services.add_months(MORNING, 1)
    elif route == "review-period":
        assert opened.context["current"].pk == old.pk
        assert int(hidden(opened, "shown_version")) == old.pk
        refused = client.post(url, period_payload(opened))
        assert refused.status_code == 200
        assert services.STALE in refused.context["form"].non_field_errors()
        assert fresh(document).review_months == 1
        assert refused.context["current"].pk == new.pk
        assert int(hidden(refused, "shown_version")) == new.pk
        assert client.post(url, period_payload(refused)).status_code == 302
        assert fresh(document).review_months == 3
    else:
        assert opened.context["version"].pk == opened.context["document"].current_id == old.pk
        assert opened.context["document"].next_review == services.add_months(old.effective_from, 1)
        refused = client.post(
            url,
            {
                "expected_revision": hidden(opened, "expected_revision"),
                "shown_digest": hidden(opened, "shown_digest"),
                "outcome": "no_change",
                "confirm_password": PASSWORD,
            },
        )
        assert services.REVIEW_NOT_IN_EFFECT in refused.context["form"].non_field_errors()
        assert not Review.objects.filter(document=document).exists()
        assert client.get(review_url(document, new)).context["version"].pk == new.pk


def test_download_and_the_following_request_use_their_respective_days(
    replacement, tech, monkeypatch
):
    document, old, new = replacement
    before = before_midnight()
    with at(before):
        client = browser(tech)
    cross_midnight_while_reading(monkeypatch, before)
    old_url = reverse("documents:version-file", args=[document.pk, old.pk])
    new_url = reverse("documents:version-file", args=[document.pk, new.pk])
    file = client.get(old_url)
    assert file.status_code == 200 and old.download_name in file["Content-Disposition"]
    assert client.get(old_url).status_code == 404
    file = client.get(new_url)
    assert file.status_code == 200 and new.download_name in file["Content-Disposition"]


def test_period_redraw_starts_a_fresh_day_after_field_validation(replacement, lead, monkeypatch):
    document, first, successor = replacement
    url = period_url(document)
    now = before_midnight()
    monkeypatch.setattr(timezone, "now", lambda: now)
    client = browser(lead)
    opened = client.get(url)
    assert opened.context["current"].pk == first.pk

    validate = ReviewPeriodForm.is_valid

    def validate_across_midnight(form):
        nonlocal now
        valid = validate(form)
        now = before_midnight() + timedelta(seconds=4)
        return valid

    with patch.object(ReviewPeriodForm, "is_valid", validate_across_midnight):
        redraw = client.post(url, period_payload(opened, reason=""))
    assert redraw.status_code == 200
    assert "reason" in redraw.context["form"].errors
    assert services.STALE in redraw.context["form"].non_field_errors()
    assert redraw.context["current"].pk == int(hidden(redraw, "shown_version")) == successor.pk
    assert redraw.context["document"].next_review == services.add_months(MORNING, 1)
    assert period_events(document).count() == 1
    saved = client.post(url, period_payload(redraw))
    assert saved.status_code == 302
    assert fresh(document).review_months == 3 and period_events(document).count() == 2


@pytest.mark.django_db(transaction=True)
def test_overlapping_readers_each_keep_their_own_laboratory_day(
    replacement, lead, tech, monkeypatch
):
    document, old, new = replacement
    url = detail_url(document)
    now = before_midnight()
    monkeypatch.setattr(timezone, "now", lambda: now)
    earlier, later = browser(lead), browser(tech)
    waiting, release = Event(), Event()
    read_account = views.reading_account

    def read(request):
        account = read_account(request)
        if account.pk == lead.pk:
            waiting.set()
            assert release.wait(timeout=10)
        return account

    monkeypatch.setattr(views, "reading_account", read)
    with ThreadPoolExecutor(max_workers=1) as worker:
        first = worker.submit(in_thread(lambda: earlier.get(url)))
        try:
            assert waiting.wait(timeout=10)
            now = before_midnight() + timedelta(seconds=4)
            second = later.get(url)
            assert second.status_code == 200
            assert f"<li>Version {new.label}</li>" in second.content.decode()
            assert f'datetime="{services.add_months(MORNING, 1)}"' in second.content.decode()
        finally:
            release.set()
        answer = first.result(timeout=10)
        assert answer.status_code == 200
        # Each HTTP body is independent, even when test clients capture template contexts together.
        assert f"<li>Version {old.label}</li>" in answer.content.decode()
        assert f'datetime="{services.add_months(old.effective_from, 1)}"' in answer.content.decode()
