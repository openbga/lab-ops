"""The date recorded by a signed review when the signing request spans laboratory midnight."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent, SignOff
from documents import services
from documents.models import Review
from documents.tests.conftest import signed_submission

from .conftest import PASSWORD
from .test_reviews import (
    approve,
    at,
    fresh,
    in_effect,
    new_document,
    reading,
    schedule,
    set_period,
    submit,
    upload,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("replacement", [False, True], ids=["same-version", "successor-due"])
def test_signed_review_belongs_to_the_version_and_day_of_its_signature(
    client, module_on, lead, director, pdf, team, settings, monkeypatch, replacement
):
    settings.TIME_ZONE = "America/New_York"
    zone = ZoneInfo(settings.TIME_ZONE)
    before = datetime(2027, 3, 14, 23, 59, 59, 999999, tzinfo=zone)
    after = datetime(2027, 3, 15, 0, 0, 0, 1, tzinfo=zone)
    with at(before.date()):
        doc = new_document(lead, team)
        first = in_effect(lead, director, doc, pdf, day=date(2027, 3, 1))
        set_period(lead, doc, 1)
        if replacement:
            second = upload(lead, doc, pdf, label="2")
            submit(lead, doc, second)
            approve(director, doc, second)
            schedule(lead, doc, second, after.date())

    # Only the clock advances. The ordinary form, service, signature and database all run.
    now = before
    monkeypatch.setattr(timezone, "now", lambda: now)
    client.force_login(director)
    url = reverse("documents:version-review", args=[doc.pk, first.pk])
    response = client.get(url)
    assert response.status_code == 200
    assert response.context["next_if_clear"] == date(2027, 4, 14)
    submitted = signed_submission(response, reason="Reviewed the document and its current version.")
    submitted.update(
        outcome="no_change", note="Reviewed the current issue.", confirm_password=PASSWORD
    )
    sign = signoffs.sign

    def sign_at_midnight(*args, **kwargs):
        nonlocal now
        now = after
        return sign(*args, **kwargs)

    monkeypatch.setattr(signoffs, "sign", sign_at_midnight)
    submitted_response = client.post(url, submitted)
    if submitted_response.status_code == 200:
        assert replacement
        assert (
            services.REVIEW_NOT_IN_EFFECT in submitted_response.context["form"].non_field_errors()
        )
        assert not Review.objects.exists()
        assert not SignOff.objects.filter(meaning="reviewed").exists()
        assert not AuditEvent.objects.filter(action="document.reviewed").exists()
        return

    assert submitted_response.status_code == 302
    row = Review.objects.get()
    signing_day = row.sign_off.signed_at.astimezone(zone).date()
    version_on_signing_day = reading(doc, signing_day).current_id
    assert row.version_id == version_on_signing_day, (
        f"signed version {row.version.label}; effective version on the signing day "
        f"was {reading(doc, signing_day).current_label}"
    )
    next_date = reading(doc, signing_day).next_review
    expected_due = services.add_months(signing_day, 1)
    assert (row.reviewed_on, next_date) == (signing_day, expected_due), (
        f"signed {signing_day}, recorded review day {row.reviewed_on}; "
        f"next review {next_date}, expected {expected_due}"
    )
    assert signoffs.intact(row.sign_off)
    assert (
        AuditEvent.objects.get(action="document.reviewed").after["reviewed_on"]
        == signing_day.isoformat()
    )
    assert fresh(doc).revision == int(submitted["expected_revision"]) + 1


def test_review_form_shows_the_due_date_of_the_version_that_accepts_its_review(
    client, module_on, lead, director, pdf, team, settings, monkeypatch
):
    """One worker crosses midnight drawing the page; another is still on the previous day."""
    settings.TIME_ZONE = "America/New_York"
    zone = ZoneInfo(settings.TIME_ZONE)
    evening = datetime(2027, 3, 14, 23, 59, 59, tzinfo=zone)
    morning = datetime(2027, 3, 15, 0, 0, 1, tzinfo=zone)
    with at(evening.date()):
        doc = new_document(lead, team)
        v1 = in_effect(lead, director, doc, pdf, day=date(2027, 1, 10))
        set_period(lead, doc, 1)
        v2 = upload(lead, doc, pdf, label="2")
        submit(lead, doc, v2)
        approve(director, doc, v2)
        schedule(lead, doc, v2, morning.date())

    url = reverse("documents:version-review", args=[doc.pk, v1.pk])
    with at(evening):
        client.force_login(director)
    now = evening
    check_version = services.review_refusal

    def check_before_midnight(*args, **kwargs):
        nonlocal now
        refusal = check_version(*args, **kwargs)
        now = morning
        return refusal

    with monkeypatch.context() as draw:
        draw.setattr(timezone, "now", lambda: now)
        draw.setattr(services, "review_refusal", check_before_midnight)
        opened = client.get(url)
    if opened.status_code == 302:
        assert opened.url == reverse("documents:detail", args=[doc.pk])
        return

    assert opened.status_code == 200
    assert opened.context["version"].pk == v1.pk
    due_shown = opened.context["document"].next_review
    assert f'datetime="{due_shown.isoformat()}"' in opened.content.decode()
    submitted = signed_submission(opened, reason="Reviewed the document and its current version.")
    submitted.update(outcome="revision_needed", note="Update the index.", confirm_password=PASSWORD)

    with at(evening):
        saved = client.post(url, submitted)
    if saved.status_code == 200:
        assert saved.context["form"].non_field_errors() and not Review.objects.exists()
        return
    assert saved.status_code == 302
    signed = Review.objects.get()
    assert signed.version_id == v1.pk
    due_for_reviewed_version = reading(doc, signed.reviewed_on).next_review
    assert due_shown == due_for_reviewed_version, (
        f"version {v1.label} form showed {due_shown}, "
        f"accepted revision-needed review leaves it due {due_for_reviewed_version}"
    )
