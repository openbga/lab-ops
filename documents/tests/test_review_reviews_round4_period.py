"""Period forms redrawn after a change of role, version or retirement date."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.urls import reverse

from accounts.tests.test_confirm_identity import page_data
from documents import services
from documents.forms import ReviewPeriodForm

from .conftest import PASSWORD
from .test_concurrency import in_thread
from .test_review_pages import detail_url, period_url
from .test_review_reviews_round2_period import (
    MORNING,
    before_midnight,
    period_events,
    period_payload,
)
from .test_review_reviews_round2_period import (
    replacement as replacement,
)
from .test_review_reviews_round3_period import offers_save
from .test_reviews import at, fresh, new_document
from .test_reviews_round1_resolution import browser, hidden

pytestmark = pytest.mark.django_db


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("months", [7, 61], ids=["valid-fields", "invalid-field"])
def test_period_redraw_uses_role_committed_while_the_form_is_validated(
    module_on, make_user, lead, team, monkeypatch, months
):
    editor = make_user("period-editor", "supervisor", "technical")
    owner = make_user("account-owner", "admin", is_staff=True, is_superuser=True)
    document = new_document(lead, team)
    setter, accounts = browser(editor), browser(owner)
    url = period_url(document)
    sent = period_payload(setter.get(url), months=months)
    account_url = reverse("admin:accounts_user_change", args=[editor.pk])
    account_form = accounts.get(account_url).context["adminform"].form
    change = page_data(
        account_form, groups=[editor.groups.get(name="technical").pk], confirm_password=PASSWORD
    )
    validate = ReviewPeriodForm.is_valid
    with ThreadPoolExecutor(max_workers=1) as pool:

        def validate_before_role_change(form):
            result = validate(form)
            monkeypatch.setattr(ReviewPeriodForm, "is_valid", validate)
            changed = pool.submit(in_thread(lambda: accounts.post(account_url, change))).result(
                timeout=15
            )
            assert changed.status_code == 302
            return result

        monkeypatch.setattr(ReviewPeriodForm, "is_valid", validate_before_role_change)
        refused = setter.post(url, sent)

    assert refused.status_code == 200
    form = refused.context["form"]
    assert list(form.non_field_errors()) == [services.MANAGE_REFUSAL]
    assert ("review_months" in form.errors) == (months == 61)
    assert int(hidden(refused, "review_months")) == months
    assert hidden(refused, "reason") == sent["reason"]
    assert not offers_save(refused)
    assert fresh(document).revision == int(sent["expected_revision"])
    assert not period_events(document).exists()
    assert setter.get(detail_url(document)).status_code == 200


@pytest.mark.parametrize("days_until_retired", [0, 3], ids=["retired", "retiring"])
def test_retirement_removes_both_stale_warnings_and_keeps_field_errors_after_version_turnover(
    replacement, lead, admin, days_until_retired
):
    document, old, new = replacement
    url = period_url(document)
    with at(before_midnight()):
        setter, supervisor = browser(lead), browser(admin)
        opened = setter.get(url)
        assert opened.status_code == 200
        assert int(hidden(opened, "shown_version")) == old.pk
        sent = period_payload(opened, months=75, reason=" ")

    with at(MORNING):
        retire_url = reverse("documents:retire", args=[document.pk])
        retire = supervisor.get(retire_url)
        retired_on = MORNING + timedelta(days=days_until_retired)
        outcome = supervisor.post(
            retire_url,
            {
                "expected_revision": hidden(retire, "expected_revision"),
                "retired_on": retired_on.isoformat(),
                "reason": "Retire the synthetic procedure.",
            },
        )
        assert outcome.status_code == 302
        refused = setter.post(url, sent)

    assert refused.status_code == 200
    form = refused.context["form"]
    assert list(form.non_field_errors()) == [services.PERIOD_RETIRED]
    assert set(form.errors) == {"review_months", "reason", "__all__"}
    assert int(hidden(refused, "expected_revision")) == fresh(document).revision
    assert int(hidden(refused, "shown_version")) == (new.pk if days_until_retired else 0)
    assert hidden(refused, "review_months") == "75" and hidden(refused, "reason") == " "
    assert not offers_save(refused)
    assert fresh(document).review_months == 1 and period_events(document).count() == 1


def test_editor_retaining_admin_role_can_correct_stale_period_form(
    module_on, make_user, lead, team
):
    editor = make_user("dual-manager", "supervisor", "admin")
    document = new_document(lead, team)
    setter, other = browser(editor), browser(lead)
    url = period_url(document)
    old = setter.get(url)
    assert other.post(url, period_payload(other.get(url), months=4)).status_code == 302
    editor.groups.remove(editor.groups.get(name="supervisor"))

    refused = setter.post(url, period_payload(old, months=61))
    assert refused.status_code == 200
    form = refused.context["form"]
    assert list(form.non_field_errors()) == [services.STALE]
    assert "review_months" in form.errors and offers_save(refused)
    assert fresh(document).review_months == 4 and period_events(document).count() == 1
    saved = setter.post(
        url, period_payload(refused, months=7, reason="Adjust the synthetic cycle.")
    )
    assert saved.status_code == 302 and fresh(document).review_months == 7
    assert period_events(document).count() == 2
    assert period_events(document).get(reason="Adjust the synthetic cycle.").actor_id == editor.pk
