"""Business dates, review order and the list that tells staff what needs attention."""

from datetime import UTC, date, datetime

import pytest
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from documents import selectors, services
from documents.models import ReviewOutcome

from .test_review_pages import numbers, reviews_table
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
def monthly(module_on, lead, director, team, pdf):
    document = new_document(lead, team)
    version = in_effect(lead, director, document, pdf, day=date(2028, 1, 1))
    set_period(lead, document, 1)
    return document, version


def test_reviewer_can_clear_a_same_day_revision_and_both_notes_remain(
    monthly, client, director, tech
):
    document, version = monthly
    with at(date(2028, 1, 31)):
        marked = review(
            director, document, version, ReviewOutcome.REVISION_NEEDED, "Clarify units."
        )
        cleared = review(director, document, version, ReviewOutcome.NO_CHANGE, "Units confirmed.")
        client.force_login(tech)
        detail = client.get(reverse("documents:detail", args=[document.pk]))
        table = reviews_table(detail)
        assert table.index(cleared.note) < table.index(marked.note)
        assert detail.context["last_review"].pk == cleared.pk
        assert detail.context["document"].next_review == date(2028, 2, 29)
        assert detail.context["document"].review_code == selectors.REVIEW_DUE


def test_a_later_decision_still_governs_after_the_clock_steps_back_across_midnight(
    monthly, client, director, tech, lead, settings
):
    """Two successful reviews in revision order, six seconds apart on the processes' clocks."""
    settings.TIME_ZONE = "UTC"
    document, version = monthly
    set_period(lead, document, 12)
    with at(datetime(2028, 1, 31, 0, 0, 3, tzinfo=UTC)):
        first = review(director, document, version, ReviewOutcome.NO_CHANGE, "First review.")
    with at(datetime(2028, 1, 30, 23, 59, 57, tzinfo=UTC)):
        last = review(director, document, version, ReviewOutcome.REVISION_NEEDED, "Correct units.")
    # The next review date stays anchored to the genuine no-change review of 31 January.
    # Once the clock has caught up, staff should see the more recently saved decision.
    with at(date(2028, 2, 1)):
        client.force_login(tech)
        detail = client.get(reverse("documents:detail", args=[document.pk]))
        result = detail.context["document"]
        assert result.next_review == date(2029, 1, 31)
        assert {r.pk for r in detail.context["reviews"]} == {first.pk, last.pk}
        due = numbers(client.get(reverse("documents:list"), {"show": "due"}))
        assert (result.review_code, due) == (selectors.REVIEW_REVISION, [document.number])
        assert detail.context["last_review"].pk == last.pk


def test_caller_time_zone_does_not_move_the_recorded_laboratory_day(monthly, director, settings):
    settings.TIME_ZONE = "America/New_York"
    document, version = monthly
    # January 31 in the caller's zone is still January 30 in the laboratory.
    with at(datetime(2028, 1, 31, 1, 30, tzinfo=UTC)), timezone.override("UTC"):
        written = review(director, document, version, ReviewOutcome.NO_CHANGE)
    assert written.reviewed_on == date(2028, 1, 30)


def test_due_list_enters_the_window_at_laboratory_midnight(monthly, client, tech, settings):
    settings.TIME_ZONE = "America/New_York"
    document, _ = monthly
    url = reverse("documents:list")
    # The next review is February 1, so 30 days before it is January 2.
    with at(datetime(2028, 1, 2, 4, 59, 59, tzinfo=UTC)), timezone.override("UTC"):
        client.force_login(tech)
        response = client.get(url, {"show": "due"})
        assert response.status_code == 200
        before = numbers(response)
    with at(datetime(2028, 1, 2, 5, 0, tzinfo=UTC)), timezone.override("UTC"):
        response = client.get(url, {"show": "due"})
        assert response.status_code == 200
        after = numbers(response)
    assert (before, after) == ([], [document.number])


def test_due_list_sorts_the_undated_revision_and_recomputes_when_the_period_changes(
    monthly, client, lead, director, tech, team, pdf
):
    dated, _ = monthly
    undated = new_document(lead, team, number="SOP-UNDATED")
    version = in_effect(lead, director, undated, pdf, day=date(2028, 1, 1))
    with at(date(2028, 1, 3)):
        review(director, undated, version, ReviewOutcome.REVISION_NEEDED, "Revise step four.")
        client.force_login(tech)
        url = reverse("documents:list")
        for sort, expected in (
            ("next_review", [dated.number, undated.number]),
            ("-next_review", [undated.number, dated.number]),
        ):
            assert numbers(client.get(url, {"sort": sort, "show": "due"})) == expected
        set_period(lead, dated, 60)
        assert numbers(client.get(url, {"show": "due"})) == [undated.number]
        # Retirement has not yet taken effect, but upcoming reviews cease immediately.
        services.retire_document(
            actor=lead,
            document=fresh(undated),
            retired_on=date(2028, 1, 4),
            reason="Discontinued.",
            expected_revision=fresh(undated).revision,
        )
        assert numbers(client.get(url, {"show": "due"})) == []
        assert undated.number in numbers(client.get(url))


def test_scheduled_replacement_starts_its_calendar_at_laboratory_midnight(
    monthly, client, lead, director, tech, pdf, settings
):
    settings.TIME_ZONE = "America/New_York"
    document, first = monthly
    with at(date(2028, 1, 20)):
        review(director, document, first, ReviewOutcome.REVISION_NEEDED, "Revise the units.")
        second = upload(lead, document, pdf, label="2")
        submit(lead, document, second)
        approve(director, document, second)
        schedule(lead, document, second, date(2028, 1, 31))
    detail_url = reverse("documents:detail", args=[document.pk])
    url = reverse("documents:list")
    with at(datetime(2028, 1, 31, 4, 59, 59, tzinfo=UTC)):
        client.force_login(tech)
        detail = client.get(detail_url)
        assert detail.status_code == 200
        assert detail.context["current"].pk == first.pk
        assert detail.context["document"].review_code == selectors.REVIEW_REVISION
        assert "Revise the units." in reviews_table(detail)
    with at(datetime(2028, 1, 31, 5, 0, tzinfo=UTC)):
        detail = client.get(detail_url)
        assert detail.context["current"].pk == second.pk
        assert detail.context["reviews"] == []
        assert detail.context["document"].next_review == date(2028, 2, 29)
        assert detail.context["document"].review_code == selectors.REVIEW_DUE
        assert numbers(client.get(url, {"show": "due"})) == [document.number]


def test_review_date_recalculates_through_leap_centuries_and_period_changes(
    module_on, lead, director, team, pdf
):
    # PostgreSQL and Python both need the Gregorian century exception.
    document = new_document(lead, team)
    start = date(2096, 2, 29)
    in_effect(lead, director, document, pdf, day=start)
    for months, due in ((1, date(2096, 3, 29)), (48, date(2100, 2, 28)), (60, date(2101, 2, 28))):
        set_period(lead, document, months)
        assert services.add_months(start, months) == due
        assert reading(document, start).next_review == due
    set_period(lead, document, None)
    assert reading(document, start).next_review is None


@pytest.mark.parametrize("route", ["review-period", "version-review"])
def test_revision_without_a_period_shows_the_documented_status_on_the_form(
    route, monthly, client, director, lead
):
    document, version = monthly
    with at(date(2028, 1, 31)):
        set_period(lead, document, None)
        review(director, document, version, ReviewOutcome.REVISION_NEEDED, "Revise step four.")
        if route == "review-period":
            client.force_login(lead)
            args, label = [document.pk], "Next review now"
        else:
            client.force_login(director)
            args, label = [document.pk, version.pk], "Next review"
        response = client.get(reverse(f"documents:{route}", args=args))
        assert response.status_code == 200
        main = response.content.decode().split("<main", 1)[1].split("</main>", 1)[0]
        value = main.split(f"<dt>{label}</dt>", 1)[1].split("</dd>", 1)[0]
        # Adapted (round 1 resolution): the help now says the status shows alone without a date
        # when a revision is needed, and a dash otherwise.
        assert strip_tags(value).strip() == "Revision needed"
        from django.conf import settings

        name = "review-period" if route == "review-period" else "version-review"
        help_text = (settings.BASE_DIR / "docs/pages/documents" / f"{name}.json").read_text()
        assert "Revision needed alone" in help_text
