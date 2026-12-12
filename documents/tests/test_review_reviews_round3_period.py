"""Ordinary period-form submissions across a version transition, redraw, or retirement."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from documents import services, views
from documents.forms import ReviewPeriodForm

from .test_concurrency import in_thread
from .test_review_pages import detail_url, period_url, text_of
from .test_review_reviews_round2_period import (
    EVENING,
    before_midnight,
    period_events,
    period_payload,
    replacement,  # noqa: F401 - shared fixture for a replacement scheduled for tomorrow
)
from .test_reviews import at, fresh, in_effect, new_document
from .test_reviews_round1_resolution import browser, hidden

pytestmark = pytest.mark.django_db


def offers_save(page):
    return bool(re.search(r"<button\b[^>]*>\s*Save review period\s*</button>", text_of(page)))


@pytest.mark.parametrize("redraw", [False, True], ids=["get", "field-refusal"])
def test_version_dates_and_hidden_version_stay_together_as_the_page_finishes(
    replacement,  # noqa: F811 - imported pytest fixture
    lead,
    monkeypatch,
    redraw,
):
    document, old, new = replacement
    new.refresh_from_db()
    instant = [before_midnight()]
    monkeypatch.setattr(timezone, "now", lambda: instant[0])
    setter = browser(lead)
    url = period_url(document)
    if redraw:
        previous = setter.get(url)

    # The form has read its hidden version. Time advances while it is drawing the due date
    # and the visible version; the next request starts after midnight.
    reviewed = views._reviewed

    def finish_after_midnight(document, day):
        instant[0] = before_midnight() + timedelta(seconds=3)
        return reviewed(document, day)

    with monkeypatch.context() as draw:
        draw.setattr(views, "_reviewed", finish_after_midnight)
        form = setter.post(url, period_payload(previous, months=61)) if redraw else setter.get(url)
    assert int(hidden(form, "shown_version")) == form.context["current"].pk == old.pk
    assert form.context["document"].next_review == services.add_months(old.effective_from, 1)
    assert services.laboratory_today() == new.effective_from

    reason = "Retain the synthetic rationale after the replacement."
    refused = setter.post(url, period_payload(form, months=7, reason=reason))
    assert refused.status_code == 200
    assert list(refused.context["form"].non_field_errors()).count(services.STALE) == 1
    assert fresh(document).review_months == 1
    assert int(hidden(refused, "shown_version")) == refused.context["current"].pk == new.pk
    assert refused.context["document"].next_review == services.add_months(new.effective_from, 1)
    assert str(hidden(refused, "review_months")) == "7" and hidden(refused, "reason") == reason
    assert offers_save(refused)
    saved = setter.post(url, period_payload(refused, months=7, reason=reason))
    assert saved.status_code == 302 and fresh(document).review_months == 7
    assert period_events(document).get(reason=reason).actor_id == lead.pk


@pytest.mark.parametrize("legacy", [True, False], ids=["old-form", "current-form"])
def test_redraw_after_two_refused_fields_preserves_inputs_and_accepts_one_retry(
    replacement,  # noqa: F811 - imported pytest fixture
    lead,
    legacy,
):
    document, _, new = replacement
    url = period_url(document)
    with at(before_midnight()):
        setter = browser(lead)
        opened = setter.get(url)
        data = period_payload(opened, months=62, reason=" ")
        if legacy:
            del data["shown_version"]
    with at(before_midnight() + timedelta(seconds=4)):
        refused = setter.post(url, data)
        form = refused.context["form"]
        assert {"review_months", "reason"}.issubset(form.errors)
        assert list(form.non_field_errors()).count(services.STALE) == (0 if legacy else 1)
        assert str(hidden(refused, "review_months")) == "62" and hidden(refused, "reason") == " "
        assert int(hidden(refused, "shown_version")) == new.pk
        assert period_events(document).count() == 1 and offers_save(refused)
        saved = setter.post(url, period_payload(refused, months=8))
        assert saved.status_code == 302 and fresh(document).review_months == 8
        assert period_events(document).count() == 2


@pytest.mark.django_db(transaction=True)
def test_retirement_committed_during_validation_is_explained_on_redraw(
    module_on, lead, admin, director, team, pdf, monkeypatch
):
    with at(before_midnight()):
        document = new_document(lead, team)
        in_effect(lead, director, document, pdf, day=EVENING)
        setter, other = browser(lead), browser(admin)
        url = period_url(document)
        opened = setter.get(url)
        retirement_url = reverse("documents:retire", args=[document.pk])
        retirement_revision = hidden(other.get(retirement_url), "expected_revision")

        def retire():
            return other.post(
                retirement_url,
                {
                    "expected_revision": retirement_revision,
                    "retired_on": EVENING.isoformat(),
                    "reason": "Synthetic library change.",
                },
            )

        validate = ReviewPeriodForm.is_valid
        with ThreadPoolExecutor(1) as pool:

            def retire_after_validation(form):
                result = validate(form)
                monkeypatch.setattr(ReviewPeriodForm, "is_valid", validate)
                assert pool.submit(in_thread(retire)).result(timeout=15).status_code == 302
                return result

            monkeypatch.setattr(ReviewPeriodForm, "is_valid", retire_after_validation)
            sent = period_payload(opened, months=61)
            refusal = setter.post(url, sent)
        assert refusal.status_code == 200
        errors = refusal.context["form"].errors
        assert (
            "review_months" in errors
            and list(errors["__all__"]).count(services.PERIOD_RETIRED) == 1
        )
        assert not offers_save(refusal)
        assert str(hidden(refusal, "review_months")) == "61"
        assert hidden(refusal, "reason") == sent["reason"]
        assert fresh(document).retired_on == EVENING and not period_events(document).exists()


def test_retired_period_form_does_not_direct_the_reader_to_submit_again(
    module_on, lead, admin, team
):
    document = new_document(lead, team)
    setter = browser(lead)
    url = period_url(document)
    opened = setter.get(url)
    services.retire_document(
        actor=admin,
        document=document,
        expected_revision=document.revision,
        retired_on=services.laboratory_today(),
        reason="Synthetic retirement.",
    )
    refused = setter.post(url, period_payload(opened))
    assert refused.status_code == 200
    assert services.PERIOD_RETIRED in text_of(refused) and not offers_save(refused)
    assert not period_events(document).exists()
    assert "then try again" not in text_of(refused), list(
        refused.context["form"].non_field_errors()
    )


def test_redrawn_period_form_offers_only_actions_available_to_the_current_role(
    module_on, make_user, lead, team
):
    editor = make_user("period-editor", "supervisor", "technical")
    document = new_document(lead, team)
    setter = browser(editor)
    url = period_url(document)
    opened = setter.get(url)
    services.edit_document(
        actor=lead,
        document=document,
        expected_revision=document.revision,
        title="Revised synthetic method",
        owner_team=team,
        reason="Correct the details of the synthetic document.",
    )
    editor.groups.remove(editor.groups.get(name="supervisor"))

    refused = setter.post(url, period_payload(opened))
    assert refused.status_code in {200, 403}
    assert setter.get(detail_url(document)).status_code == 200
    assert not period_events(document).exists()
    if refused.status_code == 200 and offers_save(refused):
        retry = setter.post(url, period_payload(refused))
        assert retry.status_code == 403 and not period_events(document).exists()
        pytest.fail(
            "A technical-only reader was offered Save review period; following it returned 403."
        )
