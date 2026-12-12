"""Round-two review period decisions at a version transition and after retirement."""

import re
from datetime import date, datetime, time, timedelta
from functools import partial
from itertools import chain, repeat
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from documents import services

from .test_review_pages import period_url, text_of
from .test_review_reviews_round1_concurrent import with_overlapping_transactions
from .test_reviews import approve, at, fresh, in_effect, new_document, schedule, submit, upload
from .test_reviews_round1_resolution import browser, hidden

pytestmark = pytest.mark.django_db

EVENING = date(2027, 3, 31)
MORNING = EVENING + timedelta(days=1)


@pytest.fixture
def replacement(module_on, lead, director, team, pdf):
    with at(EVENING):
        document = new_document(lead, team)
        old = in_effect(lead, director, document, pdf, "1", day=EVENING - timedelta(days=70))
        new = upload(lead, document, pdf, "2")
        submit(lead, document, new)
        approve(director, document, new)
        schedule(lead, document, new, MORNING)
        services.set_review_period(
            actor=lead,
            document=document,
            review_months=1,
            reason="Monthly review of this synthetic procedure.",
            expected_revision=fresh(document).revision,
        )
    return fresh(document), old, new


def before_midnight():
    return timezone.make_aware(datetime.combine(EVENING, time(23, 59, 58)))


def period_payload(page, *, reason="Align with the synthetic programme.", months=3):
    return {
        "review_months": months,
        "reason": reason,
        "expected_revision": hidden(page, "expected_revision"),
        "shown_version": hidden(page, "shown_version"),
    }


def period_events(document):
    return AuditEvent.objects.filter(
        action="document.review_period_set", object_id=str(document.pk)
    )


def test_invalid_submission_after_midnight_reports_the_replacement_before_retry(replacement, lead):
    document, old, new = replacement
    url = period_url(document)
    with at(before_midnight()):
        setter = browser(lead)
        opened = setter.get(url)
        assert opened.context["current"].pk == old.pk
    with at(before_midnight() + timedelta(seconds=4)):
        refused = setter.post(url, period_payload(opened, reason=""))
        form = refused.context["form"]
        assert "reason" in form.errors
        assert fresh(document).review_months == 1 and period_events(document).count() == 1
        assert refused.context["current"].pk == new.pk
        assert int(hidden(refused, "shown_version")) == new.pk
        assert int(form["review_months"].value()) == 3
        notices = list(form.non_field_errors())
        retry = setter.post(url, period_payload(refused))
        assert retry.status_code == 302 and fresh(document).review_months == 3
        assert services.STALE in notices, f"Version 1 rolled to version 2; form warnings: {notices}"


@pytest.mark.parametrize("retire_in", [0, 3], ids=["retired", "retiring"])
def test_invalid_period_input_still_explains_retirement(
    module_on, lead, director, team, pdf, retire_in
):
    with at(EVENING):
        document = new_document(lead, team)
        in_effect(lead, director, document, pdf, day=EVENING)
        setter, retiring = browser(lead), browser(lead)
        period = period_url(document)
        opened = setter.get(period)
        retire = reverse("documents:retire", args=[document.pk])
        done = retiring.post(
            retire,
            {
                "retired_on": (EVENING + timedelta(days=retire_in)).isoformat(),
                "reason": "Synthetic procedure discontinued.",
                "expected_revision": hidden(retiring.get(retire), "expected_revision"),
            },
        )
        assert done.status_code == 302
        refused = setter.post(period, period_payload(opened, reason=""))
        assert refused.status_code == 200 and not period_events(document).exists()
        form = refused.context["form"]
        assert "reason" in form.errors
        assert services.PERIOD_RETIRED in form.non_field_errors(), list(form.non_field_errors())


@pytest.mark.parametrize("redraw", [False, True], ids=["get", "redraw"])
def test_form_drawn_across_midnight_is_checked_against_its_displayed_version(
    replacement, lead, redraw
):
    document, old, new = replacement
    url = period_url(document)
    with at(before_midnight()):
        setter = browser(lead)
        # The redraw also initializes a form at the beginning of the incoming POST.
        if redraw:
            original = setter.get(url)
        reads_before_midnight = 2 if redraw else 1
        days = chain(repeat(EVENING, reads_before_midnight), repeat(MORNING))
        with patch.object(services, "laboratory_today", side_effect=days):
            opened = (
                setter.post(url, period_payload(original, reason="")) if redraw else setter.get(url)
            )
        shown = opened.context["current"]
        assert shown.pk in {old.pk, new.pk}
        assert f"{shown.label}, from <time" in opened.content.decode()
        # The submit reaches another worker whose clock is still just shy of midnight.
        result = setter.post(url, period_payload(opened))
    if shown.pk == old.pk:
        assert result.status_code == 302 and fresh(document).review_months == 3
    else:
        assert (result.status_code, fresh(document).review_months) == (200, 1), (
            f"Form displayed version {shown.label}; server seeing version {old.label} returned "
            f"{result.status_code} and saved period {fresh(document).review_months}."
        )
        assert services.STALE in result.context["form"].non_field_errors()


@pytest.mark.parametrize("changed_revision", [False, True], ids=["day-only", "new-revision"])
def test_legacy_period_submission_skips_only_the_version_check(replacement, lead, changed_revision):
    document, _, _ = replacement
    url = period_url(document)
    with at(before_midnight()):
        setter = browser(lead)
        opened = setter.get(url)
        payload = period_payload(opened)
        del payload["shown_version"]
        if changed_revision:
            services.edit_document(
                actor=lead,
                document=document,
                title="Synthetic procedure, revised title",
                owner_team=document.owner_team,
                expected_revision=document.revision,
                reason="Correct the details of the synthetic document.",
            )
    with at(before_midnight() + timedelta(seconds=4)):
        result = setter.post(url, payload)
    if changed_revision:
        assert result.status_code == 200
        assert services.STALE in result.context["form"].non_field_errors()
        assert fresh(document).review_months == 1
    else:
        assert result.status_code == 302 and fresh(document).review_months == 3


@pytest.mark.django_db(transaction=True)
def test_waiting_period_change_checks_version_after_acquiring_document_lock(
    replacement, lead, admin, monkeypatch
):
    document, old, _ = replacement
    day = [EVENING]
    monkeypatch.setattr(services, "laboratory_today", lambda: day[0])
    keeping = partial(
        services.set_review_period,
        actor=admin,
        document=document,
        review_months=1,
        reason="Keep the monthly review.",
        expected_revision=document.revision,
        shown_version=old.pk,
    )
    changing = partial(
        services.set_review_period,
        actor=lead,
        document=document,
        review_months=3,
        reason="Switch to quarterly review.",
        expected_revision=document.revision,
        shown_version=old.pk,
    )

    def midnight():
        day[0] = MORNING

    assert with_overlapping_transactions(keeping, changing, while_waiting=midnight) == [
        services.STALE
    ]
    assert fresh(document).review_months == 1 and period_events(document).count() == 1
    assert fresh(document).revision == document.revision


def test_retirement_refusal_stops_offering_another_period_save(
    module_on, team, lead, director, pdf
):
    with at(EVENING):
        document = new_document(lead, team)
        in_effect(lead, director, document, pdf)
        setter, retiring = browser(lead), browser(lead)
        period = period_url(document)
        opened = setter.get(period)
        retire = reverse("documents:retire", args=[document.pk])
        retired = retiring.post(
            retire,
            {
                "expected_revision": hidden(retiring.get(retire), "expected_revision"),
                "retired_on": EVENING.isoformat(),
                "reason": "Discontinue the synthetic procedure.",
            },
        )
        assert retired.status_code == 302
        refused = setter.post(period, period_payload(opened))
        assert not period_events(document).exists() and fresh(document).review_months is None
        if refused.status_code == 302:
            assert refused.url == reverse("documents:detail", args=[document.pk])
            return

        assert refused.status_code == 200
        warnings = list(refused.context["form"].non_field_errors())
        assert services.PERIOD_RETIRED in warnings
        button = re.search(r"<button\b([^>]*)>\s*Save review period\s*</button>", text_of(refused))
        if button and not re.search(r"\bdisabled\b", button[1]):
            retry = setter.post(period, period_payload(refused))
            assert retry.status_code == 200 and services.PERIOD_RETIRED in text_of(retry)
            assert not period_events(document).exists() and fresh(document).review_months is None
            pytest.fail(
                f"Save review period remained enabled after retirement. Messages: {warnings}"
            )
