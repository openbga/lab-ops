"""A scheduled version makes an open period form stale without changing its revision."""

from datetime import timedelta

import pytest
from django.urls import reverse

from accounts.tests.test_confirm_identity import page_data
from documents import services

from .conftest import PASSWORD
from .test_review_pages import detail_url, period_url
from .test_review_reviews_round2_period import before_midnight, period_events, period_payload
from .test_review_reviews_round2_period import replacement as replacement
from .test_review_reviews_round3_period import offers_save
from .test_reviews import at, fresh
from .test_reviews_round1_resolution import browser, hidden

pytestmark = pytest.mark.django_db


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Documented limit (round 4): a reader who is no longer a supervisor or admin saves "
        "nothing, and what they typed may not be kept (a refusal of access replaces the "
        "form; docs/pages/documents/review-period.json, Stale form)."
    ),
)
def test_stale_period_form_keeps_input_after_version_turnover_and_role_change(
    replacement, make_user
):
    document, old, new = replacement
    editor = make_user("period-reader", "supervisor", "technical")
    owner = make_user("accounts-owner", "admin", is_staff=True, is_superuser=True)
    reason = "Align the synthetic checklist with the new edition."
    with at(before_midnight()):
        setter, accounts = browser(editor), browser(owner)
        opened = setter.get(period_url(document))
        sent = period_payload(opened, months=8, reason=reason)
        assert int(sent["shown_version"]) == old.pk
        events_before = period_events(document).count()

    with at(before_midnight() + timedelta(seconds=4)):
        account_url = reverse("admin:accounts_user_change", args=[editor.pk])
        account = accounts.get(account_url).context["adminform"].form
        change = page_data(
            account, groups=[editor.groups.get(name="technical").pk], confirm_password=PASSWORD
        )
        assert accounts.post(account_url, change).status_code == 302
        assert setter.get(detail_url(document)).status_code == 200
        assert services.in_effect_version(document, services.laboratory_today()).pk == new.pk
        assert fresh(document).revision == int(sent["expected_revision"])
        refused = setter.post(period_url(document), sent)

    assert fresh(document).review_months == 1 and period_events(document).count() == events_before
    assert not offers_save(refused)
    assert reason.encode() in refused.content, (
        f"Stale version {old.label} → {new.label}, same document revision: "
        f"HTTP {refused.status_code}; the submitted reason is absent."
    )
    assert str(hidden(refused, "review_months")) == "8"
    assert list(refused.context["form"].non_field_errors()) == [services.MANAGE_REFUSAL]
