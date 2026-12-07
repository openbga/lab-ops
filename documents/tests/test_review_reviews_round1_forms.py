"""Reviews as submitted from the forms that staff actually opened, with synthetic accounts."""

import re
from datetime import date, datetime, timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent, SignOff
from documents import services
from documents.models import Review, ReviewOutcome, Version

from .conftest import PASSWORD, grant
from .test_review_pages import detail_url, messages_of, period_url, review_url, text_of
from .test_reviews import approve, at, fresh, in_effect, new_document, schedule, submit, upload

pytestmark = pytest.mark.django_db
NO_CHANGE = ReviewOutcome.NO_CHANGE
REVISION = ReviewOutcome.REVISION_NEEDED


@pytest.fixture
def document(module_on, lead, team):
    return new_document(lead, team)


@pytest.fixture
def current(lead, director, document, pdf):
    return in_effect(lead, director, document, pdf)


def browser(user):
    session = Client()
    session.force_login(user)
    return session


def form_revision(response):
    assert response.status_code == 200
    revision = response.context["form"]["expected_revision"].value()
    assert re.search(rf'name="expected_revision" value="{int(revision)}"', text_of(response))
    return int(revision)


def sign(session, url, form, *, outcome=NO_CHANGE, note="", password=PASSWORD):
    return session.post(
        url,
        {
            "expected_revision": form_revision(form),
            # Adopted (coordinator): what the page's hidden field sends, as a browser does.
            "shown_digest": form.context["form"]["shown_digest"].value() or "",
            "outcome": outcome,
            "note": note,
            "confirm_password": password,
        },
    )


def change_period(session, url, form, *, months=4, reason="Updated synthetic schedule."):
    return session.post(
        url,
        {
            "review_months": months,
            "reason": reason,
            "expected_revision": form_revision(form),
            # Adopted (coordinator): what the page's hidden field sends, as a browser does.
            "shown_version": form.context["form"]["shown_version"].value(),
        },
    )


def check_review_count(count):
    assert Review.objects.count() == count
    assert SignOff.objects.filter(meaning="reviewed").count() == count
    assert AuditEvent.objects.filter(action="document.reviewed").count() == count


def test_period_save_and_signing_each_use_the_revision_the_browser_saw(
    document, current, lead, director
):
    setter, reviewer = browser(lead), browser(director)
    period, url = period_url(document), review_url(document, current)
    period_form, review_form = setter.get(period), reviewer.get(url)
    assert form_revision(period_form) == form_revision(review_form)
    assert change_period(setter, period, period_form).status_code == 302
    still_open = setter.get(period)

    note = "Check the synthetic example again."
    stale = sign(reviewer, url, review_form, outcome=REVISION, note=note)
    assert services.STALE in stale.context["form"].non_field_errors()
    assert note in text_of(stale) and "Every 4 months" in text_of(stale)
    check_review_count(0)
    assert sign(reviewer, url, stale, outcome=REVISION, note=note).status_code == 302
    check_review_count(1)
    assert signoffs.signed(Review.objects.get().sign_off)["record"]["review"] == {
        "note": note,
        "outcome": REVISION,
        "review_months": 4,
    }

    stale_period = change_period(setter, period, still_open, months=7)
    assert services.STALE in stale_period.context["form"].non_field_errors()
    assert fresh(document).review_months == 4
    assert change_period(setter, period, stale_period, months=7).status_code == 302
    assert fresh(document).review_months == 7
    assert AuditEvent.objects.filter(action="document.review_period_set").count() == 2


def test_two_reviewer_browsers_must_read_the_first_review_before_signing_another(
    document, current, director, make_user
):
    other = grant(make_user("second-reviewer", "technical"), "approve_procedures")
    first, second = browser(director), browser(other)
    url = review_url(document, current)
    first_form, second_form = first.get(url), second.get(url)
    assert (
        sign(first, url, first_form, outcome=REVISION, note="Replace sample code.").status_code
        == 302
    )
    refused = sign(second, url, second_form, note="Synthetic example rechecked.")
    assert services.STALE in refused.context["form"].non_field_errors()
    assert "revision needed, by" in text_of(refused)
    check_review_count(1)
    assert sign(second, url, refused, note="Synthetic example rechecked.").status_code == 302
    check_review_count(2)
    assert list(Review.objects.order_by("pk").values_list("outcome", "sign_off__signed_by_id")) == [
        (REVISION, director.pk),
        (NO_CHANGE, other.pk),
    ]
    assert Version.objects.filter(document=document).count() == 1


def test_publication_at_laboratory_midnight_closes_the_previous_review_form(
    document, lead, director, pdf, settings
):
    settings.TIME_ZONE = "America/New_York"
    evening = datetime(2026, 11, 12, 23, 59, 50, tzinfo=ZoneInfo(settings.TIME_ZONE))
    morning = evening + timedelta(seconds=20)
    with at(evening):
        first = in_effect(lead, director, document, pdf, "1", day=evening.date())
        second = upload(lead, document, pdf, "2")
        submit(lead, document, second)
        approve(director, document, second)
        schedule(lead, document, second, morning.date())
        reviewer = browser(director)
        url = review_url(document, first)
        open_form = reviewer.get(url)
        revision = form_revision(open_form)

    with at(morning):
        assert fresh(document).revision == revision
        refused = sign(reviewer, url, open_form)
        assert services.REVIEW_NOT_IN_EFFECT in text_of(refused)
        assert 'name="confirm_password"' not in text_of(refused)
        check_review_count(0)
        current_url = review_url(document, second)
        assert sign(reviewer, current_url, reviewer.get(current_url)).status_code == 302
        assert Review.objects.get().version_id == second.pk


def test_the_next_review_matches_the_date_the_signer_was_shown_across_midnight(
    document, lead, director, pdf, settings
):
    settings.TIME_ZONE = "America/New_York"
    evening = datetime(2026, 11, 12, 23, 59, 50, tzinfo=ZoneInfo(settings.TIME_ZONE))
    with at(evening):
        version = in_effect(lead, director, document, pdf, day=evening.date())
        supervisor, reviewer = browser(lead), browser(director)
        period = period_url(document)
        assert (
            change_period(supervisor, period, supervisor.get(period), months=1).status_code == 302
        )
        url = review_url(document, version)
        form = reviewer.get(url)
        preview = form.context["next_if_clear"]
        assert preview == date(2026, 12, 12) and preview.isoformat() in text_of(form)

        # Adapted (round 1 resolution): the form gives the day as the one if signed today; the
        # period counts from the day the review is signed.
        shown = " ".join(re.sub(r"<[^>]+>", " ", text_of(form)).split())
        assert f"on {preview.isoformat()} if you sign today" in shown

    with at(evening + timedelta(seconds=20)):
        assert sign(reviewer, url, form).status_code == 302
        review = Review.objects.get()
        assert review.reviewed_on == date(2026, 11, 13)
        recorded = reviewer.get(detail_url(document)).context["document"].next_review
        assert recorded == date(2026, 12, 13)


@pytest.mark.parametrize("days_ahead", [0, 9])
def test_retirement_after_both_forms_open_preserves_the_period_and_refuses_signing(
    document, current, lead, director, days_ahead
):
    supervisor, reviewer = browser(lead), browser(director)
    period, review = period_url(document), review_url(document, current)
    old_period, old_review = supervisor.get(period), reviewer.get(review)
    retire_url = reverse("documents:retire", args=[document.pk])
    retirement = supervisor.post(
        retire_url,
        {
            "retired_on": (timezone.localdate() + timedelta(days=days_ahead)).isoformat(),
            "reason": "Example retired.",
            "expected_revision": form_revision(supervisor.get(retire_url)),
        },
    )
    assert retirement.status_code == 302
    refused = sign(reviewer, review, old_review)
    assert services.REVIEW_RETIRED in text_of(refused)
    assert 'name="confirm_password"' not in text_of(refused)
    period_result = change_period(supervisor, period, old_period)
    # Adapted in round 3: the retirement is said, and not the stale message (no Save is offered).
    assert services.PERIOD_RETIRED in text_of(period_result)
    assert services.STALE not in text_of(period_result)
    assert fresh(document).review_months is None
    check_review_count(0)


def test_a_password_change_after_opening_requires_sign_in_again(document, current, director):
    reviewer = browser(director)
    url = review_url(document, current)
    opened = reviewer.get(url)
    director.set_password("different-synthetic-password")
    director.save(update_fields=["password"])
    answer = sign(reviewer, url, opened)
    assert answer.status_code == 302
    assert answer.url.split("?")[0] == reverse("account_login")
    check_review_count(0)


def test_the_form_and_signed_record_agree_and_the_note_stays_out_of_history(
    document, current, lead, director, caplog
):
    supervisor, reviewer = browser(lead), browser(director)
    url, period = review_url(document, current), period_url(document)
    reason = "Use the synthetic calibration interval."
    assert (
        change_period(supervisor, period, supervisor.get(period), reason=reason).status_code == 302
    )
    note = "Recheck the example's second control."
    opened = reviewer.get(url)
    page = text_of(opened)
    for fact in (
        document.number,
        document.title,
        current.label,
        current.effective_from.isoformat(),
        current.sha256,
        current.content_type,
        f"{current.size} bytes",
        "Every 4 months",
    ):
        assert fact in page
    caplog.clear()
    result = sign(reviewer, url, opened, outcome=REVISION, note=note)
    assert result.status_code == 302 and result.url == detail_url(document)
    record = Review.objects.get()
    payload = signoffs.signed(record.sign_off)
    assert record.sign_off.checksum == sha256(record.sign_off.content.encode()).hexdigest()
    assert payload["record"] == {
        "document": {
            "id": document.pk,
            "type": document.doc_type,
            "number": document.number,
            "title": document.title,
        },
        "version": {
            "id": current.pk,
            "label": current.label,
            "effective_from": current.effective_from.isoformat(),
            "file": {
                "content_type": current.content_type,
                "size": current.size,
                "sha256": current.sha256,
            },
        },
        "review": {"note": note, "outcome": REVISION, "review_months": 4},
    }
    event = AuditEvent.objects.get(action="document.reviewed")
    assert event.after["checksum"] == record.sign_off.checksum
    assert event.after["outcome"] == REVISION
    assert event.after["version"] == current.pk and event.after["review"] == record.pk
    updated = reviewer.get(result.url)
    assert note in text_of(updated)
    history = updated.context["history"]
    assert reason in str(history)
    assert "Review signed: revision needed." in " ".join(messages_of(updated))
    for surface in (
        str(history),
        str(event.after),
        event.reason,
        caplog.text,
        result.url,
        str(messages_of(updated)),
    ):
        assert note not in surface and PASSWORD not in surface


def test_retirement_is_explained_on_the_submit_of_a_period_form(document, current, lead, director):
    """When retirement makes another save impossible the page explains the permanent refusal."""
    supervisor, other = browser(lead), browser(lead)
    url = period_url(document)
    drawn = supervisor.get(url)
    retire_url = reverse("documents:retire", args=[document.pk])
    result = other.post(
        retire_url,
        {
            "retired_on": timezone.localdate().isoformat(),
            "reason": "Example retired.",
            "expected_revision": form_revision(other.get(retire_url)),
        },
    )
    assert result.status_code == 302
    submitted = change_period(supervisor, url, drawn)
    errors = list(submitted.context["form"].non_field_errors())
    assert services.PERIOD_RETIRED in errors


def test_no_change_preview_accounts_for_a_genuine_later_dated_review(
    document, lead, director, make_user, pdf
):
    """Both signings are genuine; the second process reads a slightly earlier clock."""
    evening = datetime(2026, 11, 12, 23, 59, 50, tzinfo=timezone.get_default_timezone())
    first_clock = evening + timedelta(seconds=20)
    second_reviewer = grant(make_user("other-shift", "technical"), "approve_procedures")
    with at(evening):
        version = in_effect(lead, director, document, pdf, day=evening.date())
        setter = browser(lead)
        period = period_url(document)
        assert change_period(setter, period, setter.get(period), months=1).status_code == 302
        url = review_url(document, version)
        first, second = browser(director), browser(second_reviewer)
    with at(first_clock):
        assert sign(first, url, first.get(url)).status_code == 302
    with at(evening):
        form = second.get(url)
        preview = form.context["next_if_clear"]
        assert preview.isoformat() in text_of(form)
        assert sign(second, url, form).status_code == 302
        check_review_count(2)
        actual = second.get(detail_url(document)).context["document"].next_review
        assert actual == preview, f"form showed {preview}, accepted review now due {actual}"


def test_period_form_reflects_a_replacement_that_took_effect_while_it_was_open(
    document, lead, director, pdf, settings
):
    settings.TIME_ZONE = "America/New_York"
    evening = datetime(2026, 11, 12, 23, 59, 50, tzinfo=ZoneInfo(settings.TIME_ZONE))
    morning = evening + timedelta(seconds=20)
    with at(evening):
        old = in_effect(lead, director, document, pdf, "1", day=evening.date() - timedelta(days=60))
        replacement = upload(lead, document, pdf, "2")
        submit(lead, document, replacement)
        approve(director, document, replacement)
        schedule(lead, document, replacement, morning.date())
        setter = browser(lead)
        url = period_url(document)
        assert change_period(setter, url, setter.get(url), months=1).status_code == 302
        opened = setter.get(url)
        assert opened.context["current"].pk == old.pk
        old_due = opened.context["document"].next_review
        assert old_due < evening.date()
    with at(morning):
        now = setter.get(url)
        assert now.context["current"].pk == replacement.pk
        assert now.context["document"].next_review > morning.date()
        submitted = change_period(setter, url, opened, months=3)
        stored = fresh(document).review_months
        assert stored == 1, (
            f"form showed version {old.label}, period {stored} saved against version "
            f"{replacement.label}"
        )
        assert submitted.context["current"].pk == replacement.pk


def test_the_recorded_signer_name_matches_the_sign_off_statement(document, current, director):
    director.first_name, director.last_name = "Robin", "Example"
    director.save(update_fields=["first_name", "last_name"])
    reviewer = browser(director)
    url = review_url(document, current)
    opened = reviewer.get(url)
    name_shown = opened.context["signer"].get_full_name()
    statement = text_of(opened).split("By entering your password")[1].split("</p>")[0]
    assert name_shown in statement

    director.first_name = "Rowan"
    director.save(update_fields=["first_name"])
    result = sign(reviewer, url, opened)
    if Review.objects.exists():
        stored_name = Review.objects.get().sign_off.signer_name
        assert stored_name == name_shown, f"form named {name_shown}, signature named {stored_name}"
    else:
        assert result.status_code == 200
        assert director.get_full_name() in text_of(result)
