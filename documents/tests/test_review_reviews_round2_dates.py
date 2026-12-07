"""Signing order and the laboratory calendar on documents, forms and the demonstration seed."""

import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import ValidationError
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.seeding import SeedContext
from documents import seed, selectors, services
from documents.models import Review
from teams.models import Team

from .test_review_pages import detail_url, period_url, review_url, text_of
from .test_reviews import (
    NO_CHANGE,
    REVISION,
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
def document(module_on, lead, team):
    return new_document(lead, team)


def signed_in(user):
    client = Client()
    client.force_login(user)
    return client


def test_latest_clear_and_latest_decision_follow_signing_order_on_every_review_surface(
    document, lead, director, tech, pdf
):
    version = in_effect(lead, director, document, pdf, day=date(2026, 1, 1))
    set_period(lead, document, 1)
    with at(date(2026, 6, 20)):
        a = review(director, document, version, NO_CHANGE, "Original clear decision.")
    with at(date(2026, 6, 10)):
        b = review(director, document, version, NO_CHANGE, "Later clear decision.")
    with at(date(2026, 6, 4)):
        c = review(director, document, version, REVISION, "Check the replacement part.")

    with at(date(2026, 6, 5)):
        reviewer = signed_in(director)
        reader = signed_in(tech)
        found = reading(document, date(2026, 6, 5))
        assert found.last_review_on == c.reviewed_on
        assert found.next_review == date(2026, 7, 10)
        assert found.review_code == selectors.REVIEW_REVISION
        for client in [reader, reviewer]:
            detail = client.get(detail_url(document))
            assert [r.pk for r in detail.context["reviews"]] == [c.pk, b.pk, a.pk]
            assert detail.context["last_review"].pk == c.pk
            due = client.get(reverse("documents:list"), {"show": "due"})
            assert [d.pk for d in due.context["page_obj"]] == [document.pk]
        form = reviewer.get(review_url(document, version))
        assert form.context["last_review"].pk == c.pk
        assert form.context["next_if_clear"] == date(2026, 7, 5)
        d = review(director, document, version, NO_CHANGE, "Replacement confirmed.")
        cleared = reading(document, date(2026, 6, 5))
        assert cleared.last_review_on == d.reviewed_on
        assert cleared.next_review == form.context["next_if_clear"]
        assert cleared.review_code == selectors.REVIEW_DUE


@pytest.mark.parametrize(
    "lab,caller",
    [
        ("Asia/Tokyo", "Pacific/Honolulu"),
        ("America/Anchorage", "Pacific/Auckland"),
    ],
)
def test_schedule_replace_and_retire_follow_lab_midnight_on_forms_and_reads(
    document, lead, director, tech, pdf, settings, lab, caller
):
    settings.TIME_ZONE = lab
    before = datetime(2028, 10, 30, 23, 58, tzinfo=ZoneInfo(lab))
    after = before + timedelta(minutes=3)
    first = in_effect(lead, director, document, pdf, day=date(2028, 9, 1))
    with at(before), timezone.override(caller):
        supervisor = signed_in(lead)
        reader = signed_in(tech)
        approver = signed_in(director)
        second = upload(lead, document, pdf, label="2")
        submit(lead, document, second)
        approve(director, document, second)
        schedule_url = reverse("documents:version-schedule", args=[document.pk, second.pk])
        form = supervisor.get(schedule_url).context["form"]
        assert form["effective_from"].value() == before.date()
        schedule(lead, document, second, after.date())
        assert services.open_version(document).pk == second.pk
        assert selectors.readable_version(tech, first.pk).pk == first.pk
        assert reader.get(detail_url(document)).context["current"].pk == first.pk
        assert (
            supervisor.get(period_url(document)).context["form"]["shown_version"].value()
            == first.pk
        )
        assert approver.get(review_url(document, first)).status_code == 200
        # The upcoming replacement still blocks an upload or retirement.
        with pytest.raises(ValidationError, match="takes effect"):
            upload(lead, document, pdf, label="3")
        with pytest.raises(ValidationError, match="takes effect"):
            services.retire_document(
                actor=lead,
                document=document,
                retired_on=before.date(),
                reason="End of use.",
                expected_revision=fresh(document).revision,
            )
    with at(after), timezone.override(caller):
        assert services.open_version(document) is None
        assert selectors.readable_version(tech, second.pk).pk == second.pk
        assert reader.get(detail_url(document)).context["current"].pk == second.pk
        assert (
            supervisor.get(period_url(document)).context["form"]["shown_version"].value()
            == second.pk
        )
        assert approver.get(review_url(document, first)).status_code == 302
        assert review(director, document, second).reviewed_on == after.date()
        retire_url = reverse("documents:retire", args=[document.pk])
        form = supervisor.get(retire_url).context["form"]
        assert form["retired_on"].value() == after.date()
        answer = supervisor.post(
            retire_url,
            {
                "retired_on": after.date().isoformat(),
                "reason": "End of use.",
                "expected_revision": form["expected_revision"].value(),
            },
        )
        assert answer.status_code == 302
        detail = reader.get(detail_url(document))
        assert detail.context["retired"] and detail.context["current"] is None
        retired = reader.get(reverse("documents:list"), {"show": "retired"})
        assert [d.pk for d in retired.context["page_obj"]] == [document.pk]
        assert fresh(second).retired_on == after.date()


@pytest.mark.parametrize(
    "lab,caller",
    [("America/New_York", "Pacific/Kiritimati"), ("Asia/Tokyo", "Pacific/Honolulu")],
)
def test_document_seed_replays_its_steps_on_the_specified_laboratory_days(
    module_on, make_user, settings, lab, caller
):
    settings.TIME_ZONE = lab
    make_user("demo_supervisor", "supervisor")
    make_user("demo_technical", "technical")
    make_user("demo_admin", "admin")
    Team.objects.create(slug="quality", name="Quality")
    now = datetime(2028, 9, 24, 18, 30, tzinfo=ZoneInfo(lab))
    ctx = SeedContext(password="synthetic-demo-123")
    with at(now), timezone.override(caller):
        seed.seed_records(ctx)
    assert len(ctx.created["documents"]) == 5
    glucose = ctx.created["documents"]["SOP-CHEM-012"]
    review_record = Review.objects.get(document=glucose)
    assert review_record.reviewed_on == now.date() - timedelta(days=6)
    signed = timezone.localtime(review_record.sign_off.signed_at, ZoneInfo(lab))
    assert (signed.date(), signed.hour) == (now.date() - timedelta(days=6), 12)


@pytest.mark.xfail(
    strict=True,
    reason="Documented limit (round 2, finding 4): pages show times in the active time zone, "
    "which no code path sets to anything but the deployment's TIME_ZONE (docs/architecture.md); "
    "a deployment that activates another zone per request changes every page's times alike.",
)
def test_detail_displays_review_signing_time_in_the_deployment_zone(
    document, lead, director, tech, pdf, settings
):
    settings.TIME_ZONE = "America/New_York"
    version = in_effect(lead, director, document, pdf, day=date(2028, 8, 1))
    instant = datetime(2028, 9, 10, 2, 30, tzinfo=UTC)
    with at(instant), timezone.override("Asia/Tokyo"):
        written = review(director, document, version, NO_CHANGE, "Routine review.")
        page = signed_in(tech).get(detail_url(document))
        assert written.reviewed_on == date(2028, 9, 9)
        table = text_of(page).split('aria-label="Reviews"', 1)[1].split("</table>", 1)[0]
        displayed = re.findall(r"<time[^>]*>([^<]+)</time>", table)
        assert displayed == ["2028-09-09", "2028-09-09 22:30"]
