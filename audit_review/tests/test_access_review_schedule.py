"""Access review schedules are opt-in, attributable and independent of signed decisions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.urls import reverse
from django.utils import timezone

from audit_review import access_review_schedule as schedules
from audit_review import access_reviews
from audit_review.models import AccessReviewSchedule, AccessScope
from core.models import AuditEvent
from locations.models import Region

from .conftest import enable_limits
from .test_access_reviews import sign

pytestmark = pytest.mark.django_db
FIRST = date(2026, 8, 15)
FORM = dict(first_due=FIRST, interval_days=40, expected_revision=0, reason="New schedule")


def editor(scope=AccessScope.STAFF):
    return reverse("access_review:review-schedule", args=[scope])


def test_first_save_stale_edit_and_disable(client, reviewer):
    client.force_login(reviewer)
    listing = reverse("access_review:reviews")
    page = client.get(listing)
    assert b"Staff review schedule" in page.content and b"Portal review schedule" in page.content
    assert client.get(editor()).context["form"]["expected_revision"].value() == 0
    assert not AccessReviewSchedule.objects.exists()
    assert client.post(editor(), FORM).url == listing
    assert b"15 August 2026" in client.get(listing).content
    event = AuditEvent.objects.get(action=schedules.CHANGED)
    assert event.actor == reviewer and event.reason == FORM["reason"]
    assert event.before["interval_days"] is None
    assert event.after["scope"] == AccessScope.STAFF and event.after["first_due"] == str(FIRST)

    refused = client.post(editor(), FORM | {"interval_days": 21})
    assert (
        b"The schedule changed" in refused.content and b"Currently every 40 days" in refused.content
    )
    form = refused.context["form"]
    assert form["interval_days"].value() == "21" and form["expected_revision"].value() == "1"
    assert AccessReviewSchedule.objects.get().interval_days == 40

    stopped = client.post(editor(), {"expected_revision": 1, "reason": "Pause reviews"})
    assert stopped.url == listing
    assert not schedules.scheduled_reviews(reviewer).exists()
    assert AuditEvent.objects.filter(action=schedules.CHANGED).count() == 2


@pytest.mark.parametrize(
    "bad",
    [
        {"reason": " "},
        {"interval_days": 367},
        {"interval_days": None},
        {"interval_days": 0},
        {"first_due": None},
        {"expected_revision": None},
    ],
)
def test_invalid_schedule_does_not_create_a_row(reviewer, bad):
    with pytest.raises(ValidationError):
        schedules.set_schedule(actor=reviewer, scope=AccessScope.STAFF, **(FORM | bad))
    assert not AccessReviewSchedule.objects.exists()
    assert not AuditEvent.objects.filter(action=schedules.CHANGED).exists()


def test_signatures_preceding_a_schedule_supply_the_first_deadline(client, reviewer):
    review = sign(reviewer)
    client.force_login(reviewer)
    assert "first_due" not in client.get(editor()).context["form"].fields
    assert (
        client.post(editor(), {k: v for k, v in FORM.items() if k != "first_due"}).status_code
        == 302
    )
    expected = timezone.localdate(review.signed_at, timezone.get_default_timezone()) + timedelta(
        days=40
    )
    assert schedules.scheduled_reviews(reviewer).get().due_on == expected
    review.refresh_from_db()
    assert access_reviews.intact(review)


def test_schedule_authority_checked_on_views_and_service(client, supervisor, reviewer):
    client.force_login(reviewer)
    assert client.get(editor("unknown")).status_code == 404
    schedules.set_schedule(actor=reviewer, scope=AccessScope.PORTAL, **FORM)
    enable_limits(reviewer, Region.objects.create(name="Northern service"))
    listing = client.get(reverse("access_review:reviews"))
    assert b"15 August 2026" not in listing.content and not listing.context["schedules"]
    assert all(editor(scope).encode() not in listing.content for scope in AccessScope.values)
    for actor in (supervisor, reviewer):
        client.force_login(actor)
        for scope in AccessScope.values:
            assert client.get(editor(scope)).status_code == 403
            assert client.post(editor(scope), FORM).status_code == 403
            with pytest.raises(PermissionDenied):
                schedules.current_schedule(actor, scope)
            with pytest.raises(PermissionDenied):
                schedules.set_schedule(actor=actor, scope=scope, **FORM)
    assert AccessReviewSchedule.objects.count() == 1


def test_missing_event_rolls_back_the_save(reviewer, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("Audit event failed")

    monkeypatch.setattr(schedules, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit event failed"):
        schedules.set_schedule(actor=reviewer, scope=AccessScope.STAFF, **FORM)
    assert not AccessReviewSchedule.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_simultaneous_first_edits_choose_only_one_interval(reviewer):
    start = Barrier(2, timeout=10)

    def save(days):
        try:
            start.wait()
            schedules.set_schedule(
                actor=reviewer, scope=AccessScope.STAFF, **(FORM | {"interval_days": days})
            )
            return days
        except ValidationError as exc:
            assert "schedule changed" in str(exc)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        saved = list(pool.map(save, [10, 20]))
    current = AccessReviewSchedule.objects.get()
    assert saved.count(None) == 1 and current.interval_days in saved and current.revision == 1
    assert (
        AuditEvent.objects.get(action=schedules.CHANGED).after["interval_days"]
        == current.interval_days
    )
