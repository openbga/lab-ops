"""Exercise the recorded signature day at both sides of a laboratory date boundary."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent, SignOff
from documents import services
from documents.models import Review, ReviewOutcome

from .test_review_reviews_round1_concurrent import with_overlapping_transactions
from .test_reviews import (
    approve,
    at,
    fresh,
    in_effect,
    new_document,
    reading,
    review,
    schedule,
    set_period,
    submit,
    upload,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def procedure(module_on, lead, director, pdf, team, settings):
    settings.TIME_ZONE = "America/New_York"
    with at(date(2028, 1, 10)):
        document = new_document(lead, team)
        version = in_effect(lead, director, document, pdf, day=date(2028, 1, 10))
        set_period(lead, document, 1)
    return fresh(document), version


@pytest.mark.parametrize("outcome", ReviewOutcome.values)
@pytest.mark.parametrize(
    ("signed_at", "signed_day", "next_if_clear"),
    [
        (datetime(2028, 2, 1, 0, 0, tzinfo=UTC), date(2028, 1, 31), date(2028, 2, 29)),
        (datetime(2028, 2, 1, 5, 0, tzinfo=UTC), date(2028, 2, 1), date(2028, 3, 1)),
        (datetime(2028, 11, 5, 6, 30, tzinfo=UTC), date(2028, 11, 5), date(2028, 12, 5)),
    ],
    ids=["utc-midnight", "laboratory-midnight", "fall-back-second-hour"],
)
def test_review_and_event_follow_the_signature_even_when_recorded_later(
    procedure, director, signed_at, signed_day, next_if_clear, outcome, monkeypatch
):
    document, version = procedure
    initial_due = date(2028, 2, 10)
    note = "Rechecked the form header."
    now = signed_at - timedelta(microseconds=1)
    monkeypatch.setattr(timezone, "now", lambda: now)
    sign = signoffs.sign

    def sign_then_advance(*args, **kwargs):
        nonlocal now
        now = signed_at
        signature = sign(*args, **kwargs)
        now += timedelta(days=1)
        return signature

    monkeypatch.setattr(signoffs, "sign", sign_then_advance)
    row = review(director, document, version, outcome, note)
    event = AuditEvent.objects.get(action="document.reviewed")
    assert row.reviewed_on == signed_day
    assert row.sign_off.signed_at == signed_at
    assert event.after["reviewed_on"] == signed_day.isoformat()
    assert datetime.fromisoformat(event.after["signed_at"]) == signed_at
    assert event.occurred_at == signed_at + timedelta(days=1)
    assert signoffs.intact(row.sign_off)
    assert fresh(document).revision == document.revision + 1
    expected_due = next_if_clear if outcome == ReviewOutcome.NO_CHANGE else initial_due
    assert reading(document, signed_day).next_review == expected_due


@pytest.mark.parametrize("direction", ["forward", "backward"])
def test_signature_day_refusal_preserves_prior_history_and_allows_a_clean_retry(
    procedure, lead, director, pdf, direction, monkeypatch
):
    document, old = procedure
    midnight = datetime(2028, 2, 1, tzinfo=ZoneInfo("America/New_York"))
    before, after = midnight - timedelta(microseconds=1), midnight
    with at(before):
        original = review(director, document, old, note="First review.")
        new = upload(lead, document, pdf, label="2")
        submit(lead, document, new)
        approve(director, document, new)
        schedule(lead, document, new, midnight.date())
    if direction == "forward":
        start, finish, no_longer_current, now_current = before, after, old, new
    else:
        start, finish, no_longer_current, now_current = after, before, new, old
    revision = fresh(document).revision
    with transaction.atomic():
        with monkeypatch.context() as timer:
            clock = start
            timer.setattr(timezone, "now", lambda: clock)
            sign = signoffs.sign

            def sign_at_boundary(*args, **kwargs):
                nonlocal clock
                clock = finish
                return sign(*args, **kwargs)

            timer.setattr(signoffs, "sign", sign_at_boundary)
            with pytest.raises(ValidationError, match=services.REVIEW_NOT_IN_EFFECT):
                review(director, document, no_longer_current, note="A superseded reading.")

        assert fresh(document).revision == revision
        assert list(Review.objects.values_list("pk", flat=True)) == [original.pk]
        assert list(SignOff.objects.filter(meaning="reviewed").values_list("pk", flat=True)) == [
            original.sign_off_id
        ]
        assert list(
            AuditEvent.objects.filter(action="document.reviewed").values_list(
                "after__review", flat=True
            )
        ) == [original.pk]
        with monkeypatch.context() as retry_clock:
            retry_clock.setattr(timezone, "now", lambda: finish)
            retried = review(director, document, now_current, note="Reviewed the current issue.")
    assert fresh(document).revision == revision + 1
    assert retried.version_id == now_current.pk
    assert retried.reviewed_on == finish.date()
    assert signoffs.intact(fresh(original).sign_off) and signoffs.intact(retried.sign_off)


def test_a_same_day_replacement_preserves_the_earlier_signed_review(
    procedure, lead, director, pdf, client
):
    document, old = procedure
    issue_day = date(2028, 2, 1)
    with at(issue_day):
        first = review(director, document, old, ReviewOutcome.REVISION_NEEDED, "Update the index.")
        new = upload(lead, document, pdf, label="2")
        submit(lead, document, new)
        approve(director, document, new)
        schedule(lead, document, new, issue_day)
        second = review(director, document, new, note="Index checked.")
        client.force_login(lead)
        page = client.get(reverse("documents:detail", args=[document.pk]))
    assert page.status_code == 200
    assert page.context["last_review"].pk == second.pk
    assert [r.pk for r in page.context["reviews"]] == [second.pk, first.pk]
    assert first.reviewed_on == second.reviewed_on == issue_day
    assert first.version_id != second.version_id
    assert all(signoffs.intact(r.sign_off) for r in page.context["reviews"])


@pytest.mark.django_db(transaction=True)
def test_reviewer_waiting_for_midnight_can_sign_the_successor_from_the_same_clock(
    procedure, lead, director, pdf, monkeypatch
):
    document, old = procedure
    midnight = datetime(2028, 2, 1, tzinfo=ZoneInfo("America/New_York"))
    now = midnight - timedelta(seconds=1)
    with at(now):
        successor = upload(lead, document, pdf, label="2")
        submit(lead, document, successor)
        approve(director, document, successor)
        schedule(lead, document, successor, midnight.date())
    revision = fresh(document).revision
    monkeypatch.setattr(timezone, "now", lambda: now)

    def hold_period():
        return set_period(lead, document, 1, expected_revision=revision)

    def sign_old():
        return review(director, document, old, expected_revision=revision)

    def advance():
        nonlocal now
        now = midnight

    refused = with_overlapping_transactions(hold_period, sign_old, while_waiting=advance)
    assert refused == [services.REVIEW_NOT_IN_EFFECT]
    assert fresh(document).revision == revision
    assert not SignOff.objects.filter(meaning="reviewed").exists()
    assert not AuditEvent.objects.filter(action="document.reviewed").exists()
    assert not Review.objects.exists()
    signed = review(director, document, successor, expected_revision=revision)
    assert signed.version_id == successor.pk and signed.reviewed_on == midnight.date()
    assert signed.sign_off.signed_at == midnight
    assert AuditEvent.objects.get(action="document.reviewed").after["review"] == signed.pk
