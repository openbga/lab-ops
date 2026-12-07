"""The dated document seed and its rendered review history across both clock changes."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent
from core.seeding import SeedContext
from documents import seed
from documents.models import Review
from teams.models import Team

from .test_review_pages import detail_url, text_of
from .test_reviews import at


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("anchor", "noon_utc", "explicit_day"),
    [(date(2027, 3, 20), 16, False), (date(2027, 11, 13), 17, True)],
    ids=["spring-default-day", "autumn-explicit-day"],
)
def test_seed_keeps_local_review_hour_and_audit_dates_across_clock_changes(
    module_on, make_user, settings, client, anchor, noon_utc, explicit_day
):
    settings.TIME_ZONE = "America/New_York"
    lab = ZoneInfo(settings.TIME_ZONE)
    make_user("demo_supervisor", "supervisor")
    reader = make_user("demo_technical", "technical")
    make_user("demo_admin", "admin")
    Team.objects.create(slug="quality", name="Quality")
    # An explicit run day can precede the actual seed command. With no explicit day,
    # the command runs just after the laboratory's midnight, still yesterday in Honolulu.
    command_day = anchor + timedelta(days=2) if explicit_day else anchor
    instant = datetime.combine(command_day, time(0, 15), tzinfo=lab)
    ctx = SeedContext(password="seed-test-only", day=anchor if explicit_day else None)
    with at(instant), timezone.override("Pacific/Honolulu"):
        seed.seed_records(ctx)
        assert timezone.get_current_timezone_name() == "Pacific/Honolulu"

    documents = ctx.created["documents"]
    assert len(documents) == 5
    for number, days_before in (("SOP-CHEM-012", 6), ("POL-PRIV-001", 45)):
        document = documents[number]
        review = Review.objects.select_related("sign_off").get(document=document)
        day = anchor - timedelta(days=days_before)
        assert review.reviewed_on == day
        signature = review.sign_off
        assert signoffs.intact(signature)
        expected = datetime.combine(day, time(12), tzinfo=lab)
        assert signature.signed_at.replace(microsecond=0) == expected
        event = AuditEvent.objects.get(
            action="document.reviewed", object_id=str(document.pk), object_type="documents.document"
        )
        assert event.after["reviewed_on"] == day.isoformat()
        assert event.occurred_at >= signature.signed_at
        assert event.occurred_at.replace(microsecond=0) == expected
        if days_before == 6:
            assert signature.signed_at.astimezone(UTC).hour == noon_utc

    retired = documents["SOP-MIC-003"]
    retirement_day = anchor - timedelta(days=30)
    retired.refresh_from_db()
    assert retired.retired_on == retirement_day
    retired_event = AuditEvent.objects.get(action="document.retired", object_id=str(retired.pk))
    assert retired_event.occurred_at.replace(microsecond=0) == datetime.combine(
        retirement_day, time(16), tzinfo=lab
    )

    with at(instant):
        client.force_login(reader)
        response = client.get(detail_url(documents["SOP-CHEM-012"]))
    assert response.status_code == 200
    reviews_table = text_of(response).split('aria-label="Reviews"', 1)[1].split("</table>", 1)[0]
    assert f"{anchor - timedelta(days=6)} 12:00" in reviews_table
