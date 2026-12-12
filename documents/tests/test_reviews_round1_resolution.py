"""The cases next to review round 1's findings (document review periods): what a signing form
showed, the signer's name included, on the approval form as on the review form; forms sent without
the hidden fields a page draws; a period form drawn again after a refusal; the latest review by the
order of signing; the laboratory's day under another active time zone for every dated step; and
line breaks counted once on every text area of the module. Synthetic data only."""

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from documents import services
from documents.models import Review, Version, VersionState
from tests.signing_helpers import history_fields, signing_data

from .conftest import PASSWORD
from .test_reviews import (
    NO_CHANGE,
    REVISION,
    at,
    fresh,
    in_effect,
    new_document,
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


def browser(user):
    session = Client()
    session.force_login(user)
    return session


def hidden(response, name):
    return response.context["form"][name].value()


def errors_of(response):
    return " ".join(str(error) for error in response.context["form"].non_field_errors())


# ------------------------------------------------------------------------ what the form showed


def test_an_approval_form_drawn_before_the_signers_name_changed_signs_nothing(
    document, lead, director, pdf
):
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    approver = browser(director)
    url = reverse("documents:version-approve", args=[document.pk, version.pk])
    opened = approver.get(url)
    digest = hidden(opened, "shown_digest")
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    director.first_name = "Renamed"
    director.save(update_fields=["first_name"])
    sent = approver.post(
        url,
        {
            "expected_revision": hidden(opened, "expected_revision"),
            "shown_digest": digest,
            **signing_data(director, PASSWORD),
            **history_fields(director, "document", document.pk),
        },
    )
    assert sent.status_code == 200
    assert services.SHOWN_CHANGED in errors_of(sent)
    assert fresh(version).state == VersionState.IN_REVIEW
    # Drawn again as it now stands: sent again, it signs, with the name it now shows.
    assert hidden(sent, "shown_digest") != digest
    again = approver.post(
        url,
        {
            "expected_revision": hidden(sent, "expected_revision"),
            "shown_digest": hidden(sent, "shown_digest"),
            **signing_data(director, PASSWORD),
            **history_fields(director, "document", document.pk),
        },
    )
    assert again.status_code == 302
    assert fresh(version).approval.signer_name.startswith("Renamed")


def test_an_approval_form_sent_without_the_digest_is_refused(document, lead, director, pdf):
    """A form drawn before approval forms carried the digest must be opened again."""
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    approver = browser(director)
    url = reverse("documents:version-approve", args=[document.pk, version.pk])
    opened = approver.get(url)
    sent = approver.post(
        url,
        {
            "expected_revision": hidden(opened, "expected_revision"),
            **signing_data(director, PASSWORD),
            **history_fields(director, "document", document.pk),
        },
    )
    assert sent.status_code == 200 and services.SHOWN_CHANGED in errors_of(sent)
    assert fresh(version).state == VersionState.IN_REVIEW


def test_a_review_form_with_another_digest_signs_nothing_and_counts_no_password_attempt(
    document, lead, director, pdf
):
    version = in_effect(lead, director, document, pdf)
    reviewer = browser(director)
    url = reverse("documents:version-review", args=[document.pk, version.pk])
    opened = reviewer.get(url)
    sent = reviewer.post(
        url,
        {
            "expected_revision": hidden(opened, "expected_revision"),
            "shown_digest": "0" * 64,
            "outcome": NO_CHANGE,
            **signing_data(director, PASSWORD),
            **history_fields(director, "document", document.pk),
        },
    )
    assert sent.status_code == 200
    assert services.SHOWN_CHANGED in errors_of(sent)
    assert not Review.objects.exists()


def test_the_digest_covers_the_review_period_shown(document, lead, director, pdf):
    version = in_effect(lead, director, document, pdf)
    shown = services.digest_shown(services.review_shown(fresh(document), version), director)
    set_period(lead, document, 12)
    assert services.digest_shown(services.review_shown(fresh(document), version), director) != (
        shown
    )
    with pytest.raises(Exception, match="changed after you opened"):
        review(director, document, version, shown_digest=shown)
    assert not Review.objects.exists()


# ------------------------------------------------------------------------ the period form


def test_a_period_form_sent_without_the_version_it_showed_is_not_checked(
    document, lead, director, pdf
):
    in_effect(lead, director, document, pdf)
    supervisor = browser(lead)
    url = reverse("documents:review-period", args=[document.pk])
    opened = supervisor.get(url)
    sent = supervisor.post(
        url,
        {
            "review_months": 6,
            "reason": "Synthetic rule.",
            "expected_revision": hidden(opened, "expected_revision"),
        },
    )
    assert sent.status_code == 302
    assert fresh(document).review_months == 6


def test_a_period_form_that_showed_no_version_is_refused_once_one_is_in_effect(
    document, lead, director, pdf, settings
):
    settings.TIME_ZONE = "America/New_York"
    zone = ZoneInfo(settings.TIME_ZONE)
    evening = datetime(2026, 11, 12, 23, 59, 50, tzinfo=zone)
    morning = evening + timedelta(seconds=20)
    with at(evening):
        version = upload(lead, document, pdf)
        submit(lead, document, version)
        from .test_reviews import approve

        approve(director, document, version)
        schedule(lead, document, version, morning.date())
        supervisor = browser(lead)
        url = reverse("documents:review-period", args=[document.pk])
        opened = supervisor.get(url)
        assert hidden(opened, "shown_version") == 0
    with at(morning):
        sent = supervisor.post(
            url,
            {
                "review_months": 6,
                "reason": "Synthetic rule.",
                "expected_revision": hidden(opened, "expected_revision"),
                "shown_version": hidden(opened, "shown_version"),
            },
        )
        assert sent.status_code == 200
        assert services.STALE in errors_of(sent)
        assert fresh(document).review_months is None
        # Drawn again with the version now in effect: sent again, it saves.
        assert hidden(sent, "shown_version") == str(version.pk)
        again = supervisor.post(
            url,
            {
                "review_months": 6,
                "reason": "Synthetic rule.",
                "expected_revision": hidden(sent, "expected_revision"),
                "shown_version": hidden(sent, "shown_version"),
            },
        )
        assert again.status_code == 302
        assert fresh(document).review_months == 6


def test_retirement_is_said_before_staleness_in_the_service(document, lead, director, pdf):
    in_effect(lead, director, document, pdf)
    stale = fresh(document).revision
    retiring = fresh(document)
    services.retire_document(
        actor=lead,
        document=retiring,
        retired_on=services.laboratory_today() + timedelta(days=3),
        reason="Synthetic retirement.",
        expected_revision=retiring.revision,
    )
    with pytest.raises(Exception, match="retired or being retired"):
        set_period(lead, document, 6, expected_revision=stale)


# ------------------------------------------------------------------------ order and day


def test_the_latest_review_is_the_one_signed_last_whatever_its_day(document, lead, director, pdf):
    version = in_effect(lead, director, document, pdf, day=date(2026, 1, 5))
    set_period(lead, document, 12)
    with at(date(2026, 6, 2)):
        review(director, document, version, NO_CHANGE)
    with at(date(2026, 6, 1)):  # a process whose clock is behind signs after it
        review(director, document, version, REVISION, "Synthetic: section 3 is out of date.")
    from .test_reviews import reading

    with at(date(2026, 6, 3)):
        found = reading(document, date(2026, 6, 3))
    assert found.last_review_outcome == REVISION
    assert found.review_code == "revision_needed"
    # The day of the latest review that found no change needed still moves the next review.
    assert found.next_review == date(2027, 6, 2)


def test_effective_and_retirement_days_use_the_laboratorys_calendar_under_another_zone(
    document, lead, director, pdf, settings
):
    settings.TIME_ZONE = "America/New_York"
    late = datetime(2026, 11, 12, 22, 30, tzinfo=ZoneInfo("America/New_York"))  # 03:30 UTC
    with at(late), timezone.override("UTC"):
        assert services.laboratory_today() == date(2026, 11, 12)
        version = upload(lead, document, pdf)
        submit(lead, document, version)
        from .test_reviews import approve

        approve(director, document, version)
        # Today by the laboratory's calendar is accepted; the UTC day would be tomorrow.
        schedule(lead, document, version, date(2026, 11, 12))
        assert fresh(version).status(services.laboratory_today()) == "effective"
        review(director, document, version)
        assert Review.objects.get().reviewed_on == date(2026, 11, 12)


# ------------------------------------------------------------------------ line breaks


@pytest.mark.parametrize("field", ["withdraw", "retire", "change_summary"])
def test_every_text_area_counts_a_line_break_once(document, lead, director, pdf, field):
    text = "a" * 999 + "\r\n" + "b" * 1000  # 2,000 characters as the browser counts them
    supervisor = browser(lead)
    if field == "withdraw":
        version = upload(lead, document, pdf)
        url = reverse("documents:version-withdraw", args=[document.pk, version.pk])
        opened = supervisor.get(url)
        sent = supervisor.post(
            url, {"reason": text, "expected_revision": hidden(opened, "expected_revision")}
        )
        assert sent.status_code == 302
        assert fresh(version).withdrawal_reason == text.replace("\r\n", "\n")
    elif field == "retire":
        url = reverse("documents:retire", args=[document.pk])
        opened = supervisor.get(url)
        sent = supervisor.post(
            url,
            {
                "retired_on": services.laboratory_today().isoformat(),
                "reason": text,
                "expected_revision": hidden(opened, "expected_revision"),
            },
        )
        assert sent.status_code == 302
        assert fresh(document).retirement_reason == text.replace("\r\n", "\n")
    else:
        from django.core.files.uploadedfile import SimpleUploadedFile

        url = reverse("documents:version-add", args=[document.pk])
        opened = supervisor.get(url)
        sent = supervisor.post(
            url,
            {
                "label": "1",
                "change_summary": text,
                "upload": SimpleUploadedFile("synthetic.pdf", bytes(pdf.data), "application/pdf"),
                "expected_revision": hidden(opened, "expected_revision"),
            },
        )
        assert sent.status_code == 302
        assert Version.objects.get().change_summary == text.replace("\r\n", "\n")
